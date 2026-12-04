"""Which teammates a message seats by naming them, and whom it asks.

A member's assistant (a teammate on that member's personal connection) joins a
room on its owner's say-so, and a private channel seats it only while its owner
is in it. A teammate on a team connection is nobody's assistant: whoever added
it is recorded, never asked, and need not be in a private channel for it to sit
there (owner ruling 2026-11-30)."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.domain.agent import own_calls
from app.domain.agent_instance.adapters import project_team
from app.domain.agent_instance.models import AccountConnection, AgentInstance, OwnAgent
from app.domain.block.models import Block
from app.domain.device.models import DeviceClaudeLoginRow
from app.domain.identity.handles import agent_instance_handle
from app.domain.membership.roster import roster
from app.domain.project.models import Project
from app.domain.topic.models import Topic
from app.domain.topic_membership.services import TopicMemberService
from app.domain.user.models import User
from tests.integration.conftest import registered
from tests.turn_log import a_topic

pytestmark = pytest.mark.anyio


async def _teammate(session, project_id, adder, *, personal=True, on="key"):
    """A teammate ``adder`` added on a connection that is their own
    (``personal``, so it is their assistant) or the team's: a key the platform
    holds (``on="key"``), a subscription login on a computer (``"login"``), or
    one since removed (``"gone"``)."""
    project = await session.get(Project, project_id)
    owner = adder.id if personal else None
    agent = AgentInstance(
        project_id=project_id,
        handle=f"own-{uuid.uuid4().hex[:8]}",
        configuration={},
        display_name="Claude Code",
    )
    session.add(agent)
    connection = {}
    if on == "key":
        key = AccountConnection(
            team_id=project.team_id,
            owner_user_id=owner,
            kind="api_key",
            key="sealed",
            key_last4="ABCD",
        )
        session.add(key)
        await session.flush()
        connection = {"account_connection_id": key.id}
    elif on == "login":
        login = DeviceClaudeLoginRow(
            id=f"login-{uuid.uuid4().hex[:8]}",
            team_id=project.team_id,
            owner_user_id=owner,
            installed=True,
            logged_in=True,
            checked_at=datetime.now(UTC),
        )
        session.add(login)
        await session.flush()
        connection = {"login_id": login.id}
    await session.flush()
    session.add(
        OwnAgent(
            instance_id=agent.id,
            owner_user_id=adder.id,
            harness="claude-code",
            **connection,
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
        on_key = await _teammate(session, topic.project_id, other, personal=False)
        on_login = await _teammate(
            session, topic.project_id, other, personal=False, on="login"
        )
        await _name(session, topic, on_key, on_login)
    assert set(seated) == {
        agent_instance_handle(on_key),
        agent_instance_handle(on_login),
    }


async def test_a_private_channel_keeps_out_a_teammate_whose_connection_is_gone(
    db_factory, monkeypatch
):
    """With its connection removed nothing says it is the team's, so it stays
    its adder's and needs them in the channel."""
    topic_id = await a_topic(db_factory)
    seated = _seats_recorded(monkeypatch)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        topic.members_only = True
        _me, other = await _people(session)
        gone = await _teammate(session, topic.project_id, other, on="gone")
        await _name(session, topic, gone)
    assert seated == []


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


async def test_naming_a_teammate_whose_connection_is_gone_asks_its_adder(db_factory):
    """Its connection removed, it is still its adder's: they are asked, as for
    an assistant, rather than nobody."""
    topic_id = await a_topic(db_factory)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        me, _other = await _people(session)
        gone = await _teammate(session, topic.project_id, me, on="gone")
        await _name(session, topic, gone)
        asked = await _said_by(session, gone)
        assert len(asked) == 1
        assert (asked[0].meta or {}).get("asked") == ["u"]


async def test_the_project_roster_marks_only_team_teammates_as_seated_by_naming(
    db_factory,
):
    """The composer lists a teammate outside the room only when naming it seats
    it there without anyone's say-so, so the roster marks a teammate on a team
    connection, and neither a member's assistant nor one whose connection is
    gone."""
    topic_id = await a_topic(db_factory)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        _me, other = await _people(session)
        team = await _teammate(session, topic.project_id, other, personal=False)
        login = await _teammate(
            session, topic.project_id, other, personal=False, on="login"
        )
        assistant = await _teammate(session, topic.project_id, other)
        gone = await _teammate(session, topic.project_id, other, on="gone")
        rows = {
            row["handle"]: row
            for row in (
                m.as_dict()
                for m in await roster(session, topic.project_id, team=project_team)
            )
        }
    marked = {
        handle
        for handle in map(agent_instance_handle, (team, login, assistant, gone))
        if rows[handle].get("team_connection")
    }
    assert marked == {agent_instance_handle(team), agent_instance_handle(login)}
