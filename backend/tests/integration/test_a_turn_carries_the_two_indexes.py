"""一轮带项目共看的那个索引；私聊里再带那个人自己的那一份（结论 8、54）。

记忆是两份：项目的 team 和「这个人 × 这个项目」的 private，换一个项目就是另一份。
多人的房间只带前一份：座位上的会话一轮接着一轮替不同的人回答，它为一个人读过的东
西下一轮还拿得出来。私聊里每一轮都是这个人的，所以他那一份的索引也交给会话——单独
一块，只盖他的名（`PrivateText`），正文仍由会话用 `cheese_memory` 自己读。

这里比的是会话听到了什么——注入是这套机制唯一能被看见的地方，索引怎么拼出来是实
现，不是要守的东西。
"""

import uuid
from contextlib import ExitStack
from dataclasses import replace
from unittest.mock import patch

import pytest

from app.api import deps as session_turn_deps
from app.domain.agent.chat import ChatService
from app.domain.agent.compute import ComputePool
from app.domain.agent.harness import HARNESSES
from app.domain.agent_instance.adapters import named_teammate
from app.domain.block.models import BlockKind
from app.domain.block.repositories import BlockRepository
from app.domain.event_author import AuthorType
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.writers import MemoryWriter
from app.domain.topic.services import TopicService
from tests.conftest import StubChannel, settle_turn
from tests.integration.conftest import project_service, registered

pytestmark = pytest.mark.anyio

#: 一条记忆：名字、索引里那一句、正文。索引带前两样，正文不进来。
Note = tuple[str, str, str]

TEAM: Note = ("answer-first", "项目那一份的一句话", "项目那一份的正文")
MINE: Note = ("conclusion-first", "说话这个人那一份的一句话", "说话这个人那一份的正文")
SOMEONE_ELSES: Note = ("elsewhere", "没说话那个人那一份的一句话", "别人那一份的正文")
OTHER_TEAM: Note = ("other", "隔壁项目的一句话", "隔壁项目的正文")


def _nowhere_in(told: str, *notes: Note) -> None:
    for note in notes:
        for part in note:
            assert part not in told, part


class Screen(StubChannel):
    async def send_prompt(self, screen: uuid.UUID, prompt: str) -> bool:
        self.starts(screen, session_id="indexes")
        self.stops(screen, "Done.", session_id="indexes")
        return True


async def _turn_in(factory, tmp_path, **kwargs) -> str:
    with ExitStack() as stack:
        return await _turn_on(stack, factory, tmp_path, **kwargs)


async def _turn_on(
    stack: ExitStack,
    factory,
    tmp_path,
    *,
    dm: bool,
    team: Note | None = None,
    private: dict[str, Note] | None = None,
    keeps_memory: bool = True,
    spoke_before: str | None = None,
) -> "Screen":
    """开一个项目、铺下索引、跑一轮，交回跑它的那个替身（`told` 是这一轮读到的）。

    ``team`` 是项目共看的那一条；``private`` 是 {人: 那个人的一条}——这一轮说话
    的人是 ``u``。``spoke_before`` 是在 ``u``
    之前、同一段还没回答的窗口里说过话的另一个人。``dm`` 说的是这一轮落在私聊
    里还是普通房间里。``keeps_memory`` 是这一轮跑的骨架拿不拿得到记忆工具——拿不到
    的时候，记忆那一段一个字都不该进去。
    """
    screen = Screen()
    if not keeps_memory:
        # The room's harness, as the registry says it: one that does not
        # keep the project's memory.
        entry = HARNESSES[screen.runtime.harness]
        stack.enter_context(
            patch.dict(
                HARNESSES,
                {screen.runtime.harness: replace(entry, keeps_memory=False)},
            )
        )
    svc = ChatService(
        work_runner=session_turn_deps.get_work_runner(),
        session_factory=factory,
        compute=ComputePool([screen.runtime]),
        base_system_prompt="You are Cheese.",
        workspace_root=str(tmp_path / "ws"),
    )
    async with factory() as session:
        await registered(session, "u")
        project = await project_service(session).create(name="P", owner_handle="u")
        if dm:
            topic = await TopicService(session).get_or_create_private(
                project_id=project.id,
                user_handle="u",
                named_teammate=named_teammate,
            )
        else:
            topic = await TopicService(session).create(
                project_id=project.id, title="Work", created_by="u"
            )
        topic_id = topic.id
        store = MemoryFileStore(session)

        async def put(scope: MemoryFileScope, owner: str | None, note: Note) -> None:
            name, description, body = note
            await store.create(
                project_id=project.id,
                scope=scope,
                owner_handle=owner,
                memory=Memory(
                    name=name,
                    type=MemoryType.feedback,
                    description=description,
                    body=body,
                ),
                by="cheese",
                writer=MemoryWriter.panel,
            )

        if spoke_before is not None:
            await registered(session, spoke_before)
            await BlockRepository(session).add(
                project_id=project.id,
                conversation_id=topic_id,
                author=spoke_before,
                author_type=AuthorType.participant,
                content="我先说一句",
                kind=BlockKind.message,
            )
        if team is not None:
            await put(MemoryFileScope.team, None, team)
        for owner, note in (private or {}).items():
            await put(MemoryFileScope.private, owner, note)
        await session.commit()
    async for _ in svc.converse(
        topic_id=topic_id, author="u", content="说说进展", summon=True
    ):
        pass
    await settle_turn(svc, topic_id)
    assert screen.last_system_prompt is not None
    return screen


@pytest.mark.parametrize("spoke_before", [None, "bob"], ids=["alone", "after-bob"])
async def test_a_shared_room_carries_nobodys_private_memory(
    client, tmp_path, spoke_before
):
    """一间多人的房间：项目那一份在，任何人的 private 都不在，说话这个人的也不在。

    座位上的会话一轮一轮接着用，替谁回答跟着谁换。它替 u 读过的 u 的 private 会留
    在它自己的对话里，也留在平台交给这间房执行机的那份会话记录里；下一轮替 bob
    干活时一条命令就拿得出来，而命令的输出标不上主人。所以多人房间里不给它 u 的
    索引。
    """
    screen = client.portal.call(
        lambda: _turn_in(
            client.test_request_factory,
            tmp_path,
            dm=False,
            team=TEAM,
            private={"u": MINE, "bob": SOMEONE_ELSES},
            spoke_before=spoke_before,
        )
    )
    prompt = screen.told
    assert TEAM[1] in prompt
    _nowhere_in(prompt, MINE, SOMEONE_ELSES)


async def test_a_dm_carries_the_project_index_and_the_persons_own(client, tmp_path):
    """私聊：项目那一份**加上**这个人那一份，不是二选一，而且只有私聊带后者。

    旧分支把整轮的池换成了那个人的池，于是芝士在私聊里连自己在这个项目学到的东
    西都不记得。私聊里每一轮都是这个人的，所以他的 private 索引在这里交给会话；
    别人的那一份照样不在。
    """
    screen = client.portal.call(
        lambda: _turn_in(
            client.test_request_factory,
            tmp_path,
            dm=True,
            team=TEAM,
            private={"u": MINE, "bob": SOMEONE_ELSES},
        )
    )
    prompt = screen.told
    assert TEAM[1] in prompt
    assert MINE[0] in prompt and MINE[1] in prompt
    assert MINE[2] not in prompt
    _nowhere_in(prompt, SOMEONE_ELSES)


async def test_a_harness_that_keeps_no_memory_is_not_given_the_index(client, tmp_path):
    """拿不到记忆工具的骨架（codex、pi）读到的是做不到的说明。

    索引也一样：一条读得到、改不了的索引，只会让 agent 去改一个它改不了的地方。
    这一轮的记忆在库里，只是不注入。
    """
    screen = client.portal.call(
        lambda: _turn_in(
            client.test_request_factory,
            tmp_path,
            dm=False,
            team=TEAM,
            keeps_memory=False,
        )
    )
    _nowhere_in(screen.told, TEAM)


async def test_another_projects_index_does_not_come_along(client, tmp_path):
    """另一个项目也铺了索引，它那一条不会跟过来——索引是按项目读的。"""
    # 前提：写它的那个项目里本来就读得到，否则下面那句证明不了任何事。
    here = client.portal.call(
        lambda: _turn_in(
            client.test_request_factory,
            tmp_path,
            dm=False,
            team=TEAM,
        )
    )
    assert TEAM[1] in here.told

    elsewhere = client.portal.call(
        lambda: _turn_in(
            client.test_request_factory,
            tmp_path,
            dm=False,
            team=OTHER_TEAM,
        )
    )
    assert OTHER_TEAM[1] in elsewhere.told
    _nowhere_in(elsewhere.told, TEAM)
