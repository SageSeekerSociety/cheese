"""In a multi-person place a turn reaches, of a person's private memory, only
how they want to be talked to (`communication`), and only for the people it
answers; in their private chat it reaches all of it. The platform picks and
keeps that class by the note's type, and the agent hears in the call's own
answer every write it did not keep.
"""

import uuid

import pytest

from app.core.errors import ConflictError, ForbiddenError
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.files_store import (
    MemoryFileLimit,
    MemoryFileMissing,
    MemoryFileStore,
)
from app.domain.memory.writers import MemoryWriter
from tests.support.memory_tool import (
    call,
    in_a_channel,
    in_a_private_chat,
    project_with_room,
)

pytestmark = pytest.mark.anyio

PEOPLE = {"alice": "Alice", "bob": "Bob", "u": "U"}

#: alice keeps one note of each kind a channel could be tempted by; bob one.
ALICES = {
    "reply-short": (MemoryType.communication, "给她的回复简短，先说结论"),
    "review-twice": (MemoryType.feedback, "交给她审阅的改动先多核对一遍"),
    "no-countdown": (MemoryType.project, "她认为首页不必放倒计时"),
}
BOBS = {"bob-at": (MemoryType.communication, "要他做的事直接 @ 他")}


async def _lay(factory, project_id: uuid.UUID) -> None:
    async with factory() as session:
        store = MemoryFileStore(session)
        for owner, notes in (("alice", ALICES), ("bob", BOBS)):
            for name, (kind, text) in notes.items():
                await store.create(
                    project_id=project_id,
                    scope=MemoryFileScope.private,
                    owner_handle=owner,
                    memory=Memory(name=name, type=kind, description=text, body=text),
                    by=owner,
                    writer=MemoryWriter.panel,
                )
        await session.commit()


async def _alices(factory, project_id: uuid.UUID) -> dict[str, tuple[str, str]]:
    async with factory() as session:
        rows = await MemoryFileStore(session).list(
            project_id, MemoryFileScope.private, "alice"
        )
    return {row.name: (row.memory_type.value, row.body) for row in rows}


async def _channel_turn_for_alice(factory):
    project_id, room = await project_with_room(factory)
    await _lay(factory, project_id)
    before = await _alices(factory, project_id)
    return project_id, in_a_channel(project_id, room, "alice"), before


async def test_a_channel_turn_lists_only_how_to_talk_to_the_person_it_answers(
    business_db_factory,
):
    factory = business_db_factory
    _, turn, _ = await _channel_turn_for_alice(factory)

    listed = await call(factory, turn, action="list", scope="private", owner="alice")
    asked_for_more = await call(
        factory, turn, action="list", scope="private", owner="alice", limit=100
    )

    for answer in (listed, asked_for_more):
        assert [e["name"] for e in answer.data["entries"]] == ["reply-short"]
        assert answer.data["resolved_owner"] == "alice"


async def test_her_other_notes_read_as_missing_in_a_channel(business_db_factory):
    factory = business_db_factory
    _, turn, _ = await _channel_turn_for_alice(factory)

    for name in ("review-twice", "no-countdown"):
        with pytest.raises(MemoryFileMissing) as missing:
            await call(
                factory, turn, action="read", scope="private", owner="alice", name=name
            )
        assert ALICES[name][1] not in str(missing.value)
    read = await call(
        factory, turn, action="read", scope="private", owner="alice", name="reply-short"
    )
    assert read.data["body"] == ALICES["reply-short"][1]


async def test_a_channel_turn_reaches_nothing_of_someone_it_does_not_answer(
    business_db_factory,
):
    factory = business_db_factory
    _, turn, _ = await _channel_turn_for_alice(factory)

    for action, extra in (("list", {}), ("read", {"name": "bob-at"})):
        with pytest.raises(ForbiddenError) as refused:
            await call(
                factory, turn, action=action, scope="private", owner="bob", **extra
            )
        assert BOBS["bob-at"][1] not in str(refused.value)


async def test_a_member_saying_how_to_talk_to_them_in_a_channel_is_kept_as_theirs(
    business_db_factory,
):
    factory = business_db_factory
    project_id, turn, before = await _channel_turn_for_alice(factory)

    await call(
        factory,
        turn,
        people=PEOPLE,
        action="create",
        scope="private",
        owner="alice",
        name="no-at",
        type="communication",
        description="不必 @ 她",
        body="要她定的事再 @ 她。",
    )

    assert await _alices(factory, project_id) == {
        **before,
        "no-at": ("communication", "要她定的事再 @ 她。"),
    }


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        (
            {
                "action": "create",
                "name": "bob-weak",
                "type": "feedback",
                "description": "bob 的改动多检查",
                "body": "他的改动多检查。",
            },
            ForbiddenError,
        ),
        (
            {
                "action": "update",
                "name": "reply-short",
                "body": "回复要详细",
                "expected_version": 1,
            },
            ForbiddenError,
        ),
        (
            {"action": "delete", "name": "reply-short", "expected_version": 1},
            ForbiddenError,
        ),
        (
            {
                "action": "create",
                "name": "about-u",
                "type": "communication",
                "description": "回复她时别提 u 交的东西",
                "body": "别提 u 交的东西。",
            },
            MemoryFileLimit,
        ),
    ],
    ids=["another-type", "change-hers", "delete-hers", "names-another-member"],
)
async def test_what_a_channel_may_not_write_of_hers_is_refused_and_said(
    business_db_factory, arguments, refusal
):
    """A note of another type, a change to or deletion of a note of hers already
    there, a note that names another member: none is kept, and the call's
    answer says so instead of the agent finding it gone next turn."""
    factory = business_db_factory
    project_id, turn, before = await _channel_turn_for_alice(factory)

    with pytest.raises(refusal):
        await call(
            factory, turn, people=PEOPLE, scope="private", owner="alice", **arguments
        )

    assert await _alices(factory, project_id) == before


async def test_a_name_held_by_a_note_the_channel_cannot_see_is_not_shadowed_or_shown(
    business_db_factory,
):
    factory = business_db_factory
    project_id, turn, before = await _channel_turn_for_alice(factory)

    with pytest.raises(ConflictError) as taken:
        await call(
            factory,
            turn,
            people=PEOPLE,
            action="create",
            scope="private",
            owner="alice",
            name="review-twice",
            type="communication",
            description="回复简短",
            body="回复简短。",
        )

    assert ALICES["review-twice"][1] not in str(taken.value)
    assert ALICES["review-twice"][1] not in str(getattr(taken.value, "data", ""))
    assert await _alices(factory, project_id) == before


async def test_a_private_chat_reaches_the_whole_private_memory(business_db_factory):
    """In alice's private chat every note of hers is listed, whatever its type,
    and what her turn writes there of any type is kept."""
    factory = business_db_factory
    project_id, chat = await project_with_room(factory)
    await _lay(factory, project_id)
    turn = in_a_private_chat(project_id, chat, "alice")

    listed = await call(factory, turn, action="list", scope="private")
    assert {e["name"] for e in listed.data["entries"]} == set(ALICES)

    await call(
        factory,
        turn,
        people=PEOPLE,
        action="create",
        scope="private",
        name="email-field",
        type="project",
        description="她认为报名表不加邮箱",
        body="报名表不加邮箱。",
    )
    assert (await _alices(factory, project_id))["email-field"] == (
        "project",
        "报名表不加邮箱。",
    )
    with pytest.raises(ForbiddenError):
        await call(factory, turn, action="list", scope="private", owner="bob")
