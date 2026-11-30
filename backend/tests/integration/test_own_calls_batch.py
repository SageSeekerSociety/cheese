"""Which teammates a message seats by naming them, and whom it asks.

A member's assistant (a teammate on that member's personal connection) joins a
room on its owner's say-so, and a private channel seats it only while its owner
is in it. A teammate on a team connection is nobody's assistant: whoever added
it is recorded, never asked, and need not be in a private channel for it to sit
there (owner ruling 2026-11-30)."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.domain.agent import own_calls
from app.domain.agent_instance.models import AccountConnection, AgentInstance, OwnAgent
from app.domain.block.models import Block
from app.domain.identity.handles import agent_instance_handle
from app.domain.project.models import Project
from app.domain.topic.models import Topic
from app.domain.topic_membership.services import TopicMemberService
from app.domain.user.models import User
from tests.integration.conftest import registered
from tests.turn_log import a_topic

pytestmark = pytest.mark.anyio


async def _teammate(session, project_id, adder, *, personal: bool = True):
    """A teammate ``adder`` added on a platform-held connection: their own
    (``personal``, so it is their assistant) or the team's."""
    project = await session.get(Project, project_id)
    connection = AccountConnection(
        team_id=project.team_id,
        owner_user_id=adder.id if personal else None,
        kind="api_key",
        key="sealed",
        key_last4="ABCD",
    )
    agent = AgentInstance(
        project_id=project_id,
        handle=f"own-{uuid.uuid4().hex[:8]}",
        configuration={},
        display_name="Claude Code",
    )
    session.add_all([connection, agent])
    await session.flush()
    session.add(
        OwnAgent(
            instance_id=agent.id,
            owner_user_id=adder.id,
            harness="claude-code",
            account_connection_id=connection.id,
        )
    )
    await session.flush()
    return agent.id


def _seats_recorded(monkeypatch) -> list[str]:
    seated: list[str] = []

    async def ensure(self, topic, seat):
        seated.append(seat)

    async def no_question(*args):
        pass

    monkeypatch.setattr(TopicMemberService, "ensure_agent_seat", ensure)
    monkeypatch.setattr(own_calls, "ask_owner_to_join", no_question, raising=False)
    return seated


async def _people(session):
    me = await session.scalar(select(User).where(User.username == "u"))
    other = await session.get(User, await registered(session, "other"))
    return me, other


async def _name(session, topic, *instance_ids):
    content = " ".join(f"<@{agent_instance_handle(i)}>" for i in instance_ids)
    await own_calls.seat_if_named(
        session, SimpleNamespace(settings={}), topic, content, "u"
    )


async def _said_by(session, instance_id) -> list[Block]:
    return list(
        (
            await session.scalars(
                select(Block).where(Block.author == agent_instance_handle(instance_id))
            )
        ).all()
    )


async def test_a_message_seats_personal_agents_of_different_owners(
    db_factory, monkeypatch
):
    topic_id = await a_topic(db_factory)
    seated = _seats_recorded(monkeypatch)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        me, other = await _people(session)
        mine = await _teammate(session, topic.project_id, me)
        theirs = await _teammate(session, topic.project_id, other)
        await _name(session, topic, mine, theirs, uuid.uuid4())
    assert set(seated) == {agent_instance_handle(mine), agent_instance_handle(theirs)}


async def test_a_private_channel_seats_only_agents_whose_owner_is_in_it(
    db_factory, monkeypatch
):
    """Whoever is seated reads the channel, so a private one keeps to its roster."""
    topic_id = await a_topic(db_factory)
    seated = _seats_recorded(monkeypatch)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        topic.members_only = True
        me, other = await _people(session)
        mine = await _teammate(session, topic.project_id, me)
        theirs = await _teammate(session, topic.project_id, other)
        await _name(session, topic, mine, theirs)
    assert seated == [agent_instance_handle(mine)]


async def test_a_private_channel_seats_a_team_teammate_its_adder_is_not_in(
    db_factory, monkeypatch
):
    """A teammate on a team connection is the team's, not its adder's: someone
    in the channel naming it seats it whether or not its adder is there."""
    topic_id = await a_topic(db_factory)
    seated = _seats_recorded(monkeypatch)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        topic.members_only = True
        _me, other = await _people(session)
        team = await _teammate(session, topic.project_id, other, personal=False)
        await _name(session, topic, team)
    assert seated == [agent_instance_handle(team)]


async def test_naming_a_team_teammate_into_a_room_asks_nobody(db_factory):
    topic_id = await a_topic(db_factory)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        _me, other = await _people(session)
        team = await _teammate(session, topic.project_id, other, personal=False)
        await _name(session, topic, team)
        roster, _count = await TopicMemberService(session).list_for_topic(topic.id)
        assert agent_instance_handle(team) in {m.member_handle for m in roster}
        assert await _said_by(session, team) == []


async def test_naming_an_assistant_into_a_room_asks_its_owner(db_factory):
    topic_id = await a_topic(db_factory)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        me, _other = await _people(session)
        mine = await _teammate(session, topic.project_id, me)
        await _name(session, topic, mine)
        asked = await _said_by(session, mine)
        assert len(asked) == 1
        assert asked[0].conversation_id != topic.id
        assert (asked[0].meta or {}).get("asked") == ["u"]
