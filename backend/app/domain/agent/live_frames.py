"""What an agent is in the middle of writing, told to its room as it is written.

A runner shows the block its agent is generating — text, or a tool call with its
arguments as raw JSON so far (``harness/driven/runner.py``) — and the poller
hands each change here. It goes out as a ``live`` frame on the room's channel
and nowhere else: it is not a block, nothing stores it, and a client that missed
one has lost nothing, since the next frame, or the record that lands when the
block is finished, says all of it. Empty ``blocks`` means nothing is being
written any more.

Everyone in the room sees the frame, so it goes out with credentials taken out
by the rule the session's record is read with (`session_record.service.
scrubbed`): a teammate writing a token shows ``***`` while it writes, as its
record does afterwards.
"""

import asyncio
import json
import re
import uuid

from app.core.obs import scrub_secrets
from app.domain.agent.realtime.broker import get_broker
from app.domain.session_record.service import scrubbed

#: A credential in a URL that the stream has not finished yet, before the ``@``
#: that closes it (``postgres://admin:S3cret`` on its way to ``…@db``):
#: `scrub_secrets` knows the shape only once the ``@`` is there, and a frame
#: shows every moment of the stream. Matched only at the end of the text the
#: stream stopped in, so a ``host:port`` that happens to end it is hidden too
#: until the next frame or the finished record shows it.
_URL_CREDENTIAL_SO_FAR = re.compile(r"(://[^\s:/@]+:)[^\s@/]+\Z")
#: One string of a JSON text that may still be being written: its content, an
#: escape the stream has not finished (a lone ``\``, a ``\u`` short of its
#: digits) and its closing quote once written. Outside its strings JSON has no
#: quotes, so they are found in order.
_JSON_STRING = re.compile(
    r'"((?:[^"\\]+|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*)(\\(?:u[0-9a-fA-F]{0,3})?)?("?)'
)
_BETWEEN_KEY_AND_VALUE = re.compile(r"\s*:\s*")
_KEY_ENDS = re.compile(r"\s*:")
#: A value that is not a string, written after a key: a number or a boolean
#: (``null`` holds nothing, and the record keeps it too).
_SCALAR_VALUE = re.compile(r'(\s*:\s*)(?!null\b)([^\s,}\]\[{"]+)')


def _text(text: str, *, open_end: bool) -> str:
    out = scrub_secrets(text)
    return _URL_CREDENTIAL_SO_FAR.sub(r"\1***", out) if open_end else out


def _arguments(written: str) -> str:
    """A tool call's arguments as raw JSON, so far, with each string's content
    scrubbed as the call's record will be read: decoded first, since inside
    the JSON every quote is escaped and the key=value rule would stop at the
    backslash; and a field named for a credential hidden whole. The JSON is
    left as written around them, so a reader of the partial text reads it as
    before."""
    out: list[str] = []
    at, credential = 0, False
    for found in _JSON_STRING.finditer(written):
        gap = _hidden_scalar(written[at : found.start()], credential)
        content, _unfinished, closing = found.groups()
        try:
            text = json.loads(f'"{content}"')
        except ValueError:
            return _text(written, open_end=True)
        if credential and _BETWEEN_KEY_AND_VALUE.fullmatch(gap):
            shown = "***"
        else:
            shown = _text(text, open_end=not closing)
        out.append(gap)
        if shown == text:
            out.append(found.group(0))
        else:
            # ASCII only: a string the stream cut between the halves of a
            # surrogate pair decodes to a lone half, which UTF-8 cannot carry.
            out.append(f'"{json.dumps(shown)[1:-1]}{closing}')
        at = found.end()
        credential = bool(
            closing
            and _KEY_ENDS.match(written, at)
            and scrubbed({text: "x"}) != {text: "x"}
        )
    out.append(_hidden_scalar(written[at:], credential))
    return "".join(out)


def _hidden_scalar(gap: str, credential: bool) -> str:
    """``gap``, the JSON between two strings, with the value of a field named
    for a credential hidden when it is a number or a boolean."""
    if not credential or not _SCALAR_VALUE.match(gap):
        return gap
    return _SCALAR_VALUE.sub(r'\1"***"', gap, count=1)


def _shown(blocks: list[dict]) -> list[dict]:
    """``blocks`` as the room is shown them."""
    return [
        {
            name: _arguments(value)
            if name == "arguments" and isinstance(value, str)
            else _text(value, open_end=True)
            if isinstance(value, str)
            else scrubbed(value)
            for name, value in block.items()
        }
        for block in blocks
    ]


async def publish_live(
    topic_id: uuid.UUID,
    turn_id: uuid.UUID | None,
    agent_handle: str,
    blocks: list[dict],
) -> None:

    await get_broker().publish(
        str(topic_id),
        {
            "type": "live",
            "turn_id": str(turn_id) if turn_id else None,
            "agent": agent_handle,
            # In a thread, so the loop keeps its turns: a block is sent whole
            # on every change, and a long file being written makes it as
            # large as the file (the scrub costs about 50 ms a megabyte).
            "blocks": await asyncio.to_thread(_shown, blocks),
        },
    )
