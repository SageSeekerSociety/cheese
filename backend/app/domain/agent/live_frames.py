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
import re
import uuid

from app.domain.agent.realtime.broker import get_broker
from app.domain.session_record.service import scrubbed

#: A credential in a URL that the stream has not finished yet, before the ``@``
#: that closes it (``postgres://admin:S3cret`` on its way to ``…@db``):
#: `scrub_secrets` knows the shape only once the ``@`` is there, and a frame
#: shows every moment of the stream. Matched only at the end of a block's
#: text, where the stream stopped, so a ``host:port`` that happens to end a
#: block is hidden too until the next frame or the finished record shows it.
_URL_CREDENTIAL_SO_FAR = re.compile(r"(://[^\s:/@]+:)[^\s@/]+\Z")


def _shown(blocks: list[dict]) -> list[dict]:
    """``blocks`` as the room is shown them."""
    return scrubbed(
        [
            {
                key: _URL_CREDENTIAL_SO_FAR.sub(r"\1***", value)
                if isinstance(value, str)
                else value
                for key, value in block.items()
            }
            for block in blocks
        ]
    )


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
