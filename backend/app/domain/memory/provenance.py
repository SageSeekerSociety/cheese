"""一条记忆的来源：平台盖的章，加上模型能指出的那一条消息里的一句原话。

写在 `memory_files.provenance` 上的是最小、可核验的几样：从哪条路写的
（``source_kind``）、谁写的（``actor_handle``）、什么时候（``recorded_at``）、
在哪段对话的哪一轮（``conversation_id`` / ``turn_id``）。这几样全由平台从凭证、
这一轮的授权和服务器时钟填，调用里同名的字段一概不认。

模型能给的只有一个引用：``source_ref``（这段对话里一条消息的 id）加 ``quote``
（从那条消息里摘的一句）。平台去读那条消息，核对它在这段对话里、摘的那句确实是
它（凭据清洗之后的）原文，再从那条消息上取说话的人和时间——模型因此编不出
「谁说了什么」：转述别人的话，出处只能是直接说话的那一位。

读者看到的来源按他所在的地方投影（`for_reader`）：多人的地方不给私人记忆的
来源摘录，那句话可能是在私聊里说的。
"""

import unicodedata
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationError
from app.core.obs import scrub_secrets
from app.domain.block.models import Block, BlockKind
from app.domain.day_windows import utc_now
from app.domain.memory.files import QUOTE_MAX

#: 一轮对话里 agent 调用 `cheese_memory` 写下的。
SOURCE_TURN = "turn"
#: 整理（dream）从会话记录里提取、或合并已有记忆时写下的（`memory.dream`）。
SOURCE_DREAM = "dream"


class SourceRefused(ValidationError):
    """给的来源核对不上：一个字都没写。"""


def stamp(
    *,
    source_kind: str,
    actor_handle: str,
    conversation_id: uuid.UUID | None,
    turn_id: uuid.UUID | None,
    sources: list[dict] | None = None,
    dream_run_id: uuid.UUID | None = None,
) -> dict:
    """平台盖的那一份章。``sources`` 是核对过的引用（`block_source`，整理时
    `dream.check_answer`）；``dream_run_id`` 是写下它的那一次整理。"""
    stamped: dict = {
        "source_kind": source_kind,
        "actor_handle": actor_handle,
        "recorded_at": utc_now().isoformat(),
        "conversation_id": str(conversation_id) if conversation_id else None,
        "turn_id": str(turn_id) if turn_id else None,
    }
    if dream_run_id is not None:
        stamped["dream_run_id"] = str(dream_run_id)
    if sources:
        stamped["sources"] = sources
    return stamped


def _normal(text: str) -> str:
    """比较摘录用的样子：全角半角归一、空白折成一个空格。"""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def quote_refused(quote: str) -> str | None:
    """一段摘录本身为什么不收（空、太长、像凭据）；收得下是 None。"""
    if not quote:
        # i18n-exempt: returned to the agent's tool call as the reason
        return "quote 不能空：从 source_ref 那条消息里摘一句原话"
    if len(quote) > QUOTE_MAX:
        # i18n-exempt: returned to the agent's tool call as the reason
        return f"quote {len(quote)} 字，上限 {QUOTE_MAX} 字"
    if scrub_secrets(quote) != quote:
        # i18n-exempt: returned to the agent's tool call as the reason
        return "quote 里有像凭据（密钥、token、密码）的内容，记忆不收凭据"
    return None


def quoted_from(quote: str, content: str) -> bool:
    """``quote`` 是不是 ``content`` 清洗过凭据之后的原文（空白和全角半角不计）。"""
    return _normal(quote) in _normal(scrub_secrets(content))


async def block_source(
    session: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    block_id: uuid.UUID,
    quote: str,
) -> dict:
    """核对一条引用，返回记进 ``sources`` 的那一项；核对不上就抛 `SourceRefused`。

    那条消息必须在这段对话里；摘录不超过 `QUOTE_MAX` 字、里面没有像凭据的东西，
    并且是那条消息清洗过凭据之后的原文（空白和全角半角不计）。说话的人和时间取
    自那条消息本身。"""
    quote = quote.strip()
    if refused := quote_refused(quote):
        raise SourceRefused(refused)
    block = await session.get(Block, block_id)
    if (
        block is None
        or block.conversation_id != conversation_id
        or block.kind != BlockKind.message
    ):
        # i18n-exempt: returned to the agent's tool call as the reason
        raise SourceRefused("source_ref 不是这段对话里的一条消息")
    if not quoted_from(quote, block.content or ""):
        # i18n-exempt: returned to the agent's tool call as the reason
        raise SourceRefused("quote 不是 source_ref 那条消息里的原话")
    return {
        "kind": "block",
        "id": str(block.id),
        "quote": quote,
        "author": block.author,
        "observed_at": block.created_at.isoformat(),
    }


def for_reader(provenance: dict | None, *, with_quotes: bool) -> dict:
    """读者看到的那一份来源。``with_quotes`` 为假时（多人的地方读私人记忆）去掉
    每条来源的摘录：那句话可能是在私聊里说的。"""
    shown = dict(provenance or {})
    if not with_quotes and shown.get("sources"):
        shown["sources"] = [
            {k: v for k, v in source.items() if k != "quote"}
            for source in shown["sources"]
            if isinstance(source, dict)
        ]
    return shown
