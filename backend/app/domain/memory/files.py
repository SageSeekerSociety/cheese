"""一条记忆长什么样：类型、作用域、上限，和写入前的那道判据。

一条记忆是 `memory_files` 里的一行，字段分开存：`name`（kebab-case 的名字）、
`memory_type`、`description`（索引里那一句）、`body`（这条事实本身）。agent 通过
平台工具 `cheese_memory` 读写它，人在面板上看它；没有文件，也没有手写的索引——
索引由平台按这些行现拼（`index.py`）。

这个模块是纯的：没有数据库，没有 IO，所以「什么算一条合法的记忆」可以在单测里
直接问。

**单条有上限，总量没有。** 名字、一句话描述、正文各有上限，超了就拒绝
（`breach`）：写的人手上就有这一条，当场就改得短。一个作用域有多少条不设上限，
注入时由索引的预算截断（`index.py`）。
"""

import re
from dataclasses import dataclass
from enum import StrEnum

#: 新建时名字的上限（字符）。早先写下的名字可以更长（列宽 200），读、改、删照常。
NAME_MAX = 64
#: 名字那一列的宽度。
NAME_WIDTH = 200
#: 一句话描述的上限：它是索引里的一行，照着做的就是这一句。
DESCRIPTION_MAX = 120
#: 一条记忆正文的上限（字符）。写不进这么长，多半是把排查经过当成了结论。
BODY_MAX = 1000
#: 一条 `communication` 记忆正文的上限。「回复简短，先说结论」一句话就说完；比这长
#: 的多半夹带了别的要求，而这一类是会进多人地方的那一类。
TALK_BODY_MAX = 300
#: 一段来源摘录的上限。
QUOTE_MAX = 280

#: 注入预算：每个作用域的索引各自不超过这么多行、这么多字节。
INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25 * 1024

#: 一条记忆的名字：kebab-case slug。
_NAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
#: 改动记录里一份快照的样子（`Memory.snapshot`），旧记录里的 markdown 文件也是它。
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)


class MemoryType(StrEnum):
    """五种类型：CC 的四种，加芝士自己的一种。

    `user` 是「这个人是谁」，只在本人的记忆里；`feedback` 是「你该怎么做」——纠正
    和**被认可的做法**都算，只记纠正会让 agent 越来越保守；`project` 是代码和
    git 读不出的进行中工作与约束；`reference` 是外部系统的入口。

    `communication` 是一个人要你怎么跟他说话：回复多长、先说什么、要不要 @ 他。
    它是一个人的 private 记忆里**唯一**会被带进多人地方（频道主线、任务、支线）
    的一类，所以它只能在本人的 private 里，而且由平台按类型挑、按类型收
    （`breach`），不靠提示词嘱咐。
    """

    user = "user"
    feedback = "feedback"
    project = "project"
    reference = "reference"
    communication = "communication"


class MemoryFileScope(StrEnum):
    """三级作用域。

    `team` 是这个项目所有人和所有芝士共看的一份；`private` 是「这个人 × 这个
    项目」——同一个人换一个项目读不到，同一个项目换一个人也读不到；`personal`
    是这个人自己的芝士记得的事，不在任何项目里，只有本人的芝士在本人的面板里
    读写。
    """

    team = "team"
    private = "private"
    personal = "personal"


#: 每个作用域收哪几类。team 是全项目共看的，不记某一个人是谁、要你怎么跟他说话；
#: personal 不在任何项目里，没有「多人的地方」可去，communication 在那里没有意义。
#: 和 `memory_files` 上的 `ck_memory_files_type_in_scope` 是同一条规矩。
TYPES_IN_SCOPE: dict[MemoryFileScope, tuple[MemoryType, ...]] = {
    MemoryFileScope.team: (
        MemoryType.feedback,
        MemoryType.project,
        MemoryType.reference,
    ),
    MemoryFileScope.private: tuple(MemoryType),
    MemoryFileScope.personal: (
        MemoryType.user,
        MemoryType.feedback,
        MemoryType.project,
        MemoryType.reference,
    ),
}


class MemoryFileError(ValueError):
    """这一条不是一条合法的记忆。写入端据此拒绝，理由里说清哪里不对。"""


def valid_name(name: str) -> bool:
    """`name` 是不是一个 kebab-case slug。"""
    return bool(_NAME_RE.match(name))


def clean_name(name: str) -> str:
    """调用方给的名字：去掉首尾空白和一个多余的 `.md`（agent 习惯这么写）。"""
    name = name.strip()
    return name[: -len(".md")] if name.endswith(".md") else name


@dataclass(frozen=True)
class Memory:
    """一条记忆的四个字段。"""

    name: str
    type: MemoryType
    description: str
    body: str

    def snapshot(self) -> str:
        """改动记录里存的那一份：frontmatter 加正文。和切换前的记忆文件是同一个
        样子，所以新旧记录用同一个 `parse_snapshot` 读回来。"""
        return (
            "---\n"
            f"name: {self.name}\n"
            f"description: {self.description}\n"
            f"type: {self.type.value}\n"
            "---\n\n"
            f"{self.body.strip()}\n"
        )


def parse_snapshot(text: str, *, name: str) -> Memory:
    """把一份快照读回一条记忆；读不出来就抛 :class:`MemoryFileError`。

    ``name`` 是记录行上的名字：快照里的 name 可能和它不一致（切换前文件名和
    frontmatter 各写各的），以记录行为准。
    """
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        # i18n-exempt: read by the agent and the panel through MemoryFileLimit
        raise MemoryFileError("这一版读不出 name / description / type")
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip().lower()] = value.strip()
    try:
        kind = MemoryType(fields.get("type", ""))
    except ValueError as exc:
        # i18n-exempt: read by the agent and the panel through MemoryFileLimit
        raise MemoryFileError("这一版的 type 不是五类之一") from exc
    body = text[match.end() :].strip()
    description = fields.get("description", "")
    if not body or not description:
        # i18n-exempt: read by the agent and the panel through MemoryFileLimit
        raise MemoryFileError("这一版缺 description 或正文")
    return Memory(name=name, type=kind, description=description, body=body)


def breach(
    memory: Memory,
    scope: MemoryFileScope,
    *,
    new: bool,
) -> str | None:
    """这一条写不写得进 ``scope``；写不进就说为什么。

    ``new``：这是一次新建。名字的 64 字符上限只管新建——切换前写下的长名字照样
    能改、能删，不然那几条看得见却动不了。
    """
    if not valid_name(memory.name) or len(memory.name) > NAME_WIDTH:
        # i18n-exempt: returned to the agent's tool call as the reason
        return (
            "name 必须是 kebab-case（小写字母、数字、连字符，如 "
            "integration-tests-hit-a-real-db）"
        )
    if new and len(memory.name) > NAME_MAX:
        # i18n-exempt: returned to the agent's tool call as the reason
        return f"name 最多 {NAME_MAX} 个字符，这个 {len(memory.name)} 个"
    if memory.type not in TYPES_IN_SCOPE[scope]:
        if memory.type is MemoryType.communication:
            # i18n-exempt: returned to the agent's tool call as the reason
            return (
                "communication 只记在本人的私人记忆里；项目共享记忆是全项目共看的，"
                "不记某一个人要你怎么跟他说话"
            )
        # i18n-exempt: returned to the agent's tool call as the reason
        return f"{scope.value} 记忆不收 {memory.type.value} 这一类"
    description = memory.description
    if not description.strip() or "\n" in description:
        # i18n-exempt: returned to the agent's tool call as the reason
        return "description 是一行话，不能空，也不能换行"
    if len(description) > DESCRIPTION_MAX:
        # i18n-exempt: returned to the agent's tool call as the reason
        return (
            f"description {len(description)} 字，上限 {DESCRIPTION_MAX} 字："
            "一句能照着做的主张，细节放进正文"
        )
    body = memory.body.strip()
    if not body:
        # i18n-exempt: returned to the agent's tool call as the reason
        return "正文不能空——一条记忆一件事，正文才是那件事"
    limit = TALK_BODY_MAX if memory.type is MemoryType.communication else BODY_MAX
    if len(body) > limit:
        # i18n-exempt: returned to the agent's tool call as the reason
        return (
            f"正文 {len(body)} 字，上限 {limit} 字。只写结论和它为什么成立，"
            "不写排查经过；说的是几件事就拆成几条。"
        )
    return None


def names_another(text: str, owner: str, people: dict[str, str]) -> str | None:
    """``text`` 点了本人（``owner``）以外哪一位成员（handle 或名字）；没有是 None。"""
    for handle, name in sorted(people.items()):
        if handle == owner:
            continue
        if handle and re.search(
            rf"(?<![A-Za-z0-9_-]){re.escape(handle)}(?![A-Za-z0-9_-])",
            text,
            re.IGNORECASE,
        ):
            return handle
        if name and len(name) >= 2 and name in text:
            return name
    return None
