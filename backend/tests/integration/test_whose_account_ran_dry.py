"""A spent model balance is told to whoever owns the account that ran dry.

A turn on the platform's model supply that meets a provider out of credit ran
into the platform's own account: the room reads a failed model call, and the
platform's operators are told. A turn on the team's or member's own model
connection met their account, which only they can top up: the line names that
connection and where to change it. Either way a retry is offered, for after
the top-up.
"""

import uuid

import pytest
from sqlalchemy import select

from app.domain.agent.chat import ChatService
from app.domain.agent.gateway_usage import OWN_ROUTE
from app.domain.agent.realtime.broker import InProcessBroker
from app.domain.agent.runtime import AgentWorkRunner
from app.domain.agent.service import AgentResult, AgentToolUse
from app.domain.agent.turn.steps import hooks as hook_steps
from app.domain.agent_instance.models import AccountConnection, AgentInstance, OwnAgent
from app.domain.block.repositories import BlockRepository
from app.domain.event_author import AuthorType
from app.domain.project.models import Project
from app.domain.user.models import User
from tests.conftest import stub_compute
from tests.integration import test_own_claude_code_turns as own_turns
from tests.integration.test_session_turn_event_receiver import _room

# What Anthropic says when the API account behind a key has no credit left.
CREDIT_TOO_LOW = (
    'API Error: 400 {"type":"error","error":{"type":"invalid_request_error",'
    '"message":"Your credit balance is too low to access the Anthropic API. '
    'Please go to Plans & Billing to upgrade or purchase credits."}}'
)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("route", "code"),
    [(OWN_ROUTE, "own_out_of_credit"), ("gateway", "model_error")],
)
async def test_a_spent_balance_is_told_to_whoever_owns_the_account(
    business_db_factory, tmp_path, monkeypatch, route, code
):
    factory = business_db_factory
    project, topic = await _room(factory, f"Spent balance on {route}")
    seat = await own_turns._seat(factory, project)
    broker = InProcessBroker()
    monkeypatch.setattr(hook_steps, "get_broker", lambda: broker)
    chat = ChatService(
        session_factory=factory,
        base_system_prompt="You are Cheese.",
        workspace_root=str(tmp_path),
        compute=stub_compute(),
        work_runner=AgentWorkRunner(broker),
    )
    chat.live.session_route[topic] = route
    work = uuid.uuid4()
    for event in (
        AgentToolUse(
            name="Bash", input={"command": "true"}, agent_handle=seat, session_id="s"
        ),
        AgentResult(
            text=CREDIT_TOO_LOW, session_id="s", is_error=True, agent_handle=seat
        ),
    ):
        await chat.hook_events.accept(project, topic, work, event, None, False, True)

    async with factory() as session:
        blocks = await BlockRepository(session).list_for_topic(topic)
    notices = [
        (b.meta or {})
        for b in blocks
        if b.author_type == AuthorType.platform
        and (b.meta or {}).get("event_type") == "turn_failed"
    ]
    assert notices, [(b.author_type, b.content) for b in blocks]
    assert notices[-1]["code"] == code
    assert notices[-1].get("retryable") is True


# What Moark says when the monthly allowance an organisation there gives this
# account is spent.
ALLOWANCE_SPENT = (
    "API Error: 400 litellm.BadRequestError: AnthropicException - "
    '{"error":"本月成员额度已用完，无法继续使用组织付费资源，'
    '请申请临时额度或调整成员额度后重试。"}'
)


@pytest.mark.anyio
async def test_a_spent_allowance_on_the_teams_own_connection_names_that_connection(
    business_db_factory, tmp_path, monkeypatch
):
    """The team connected Moark itself and the allowance their organisation
    there gives it is spent: the line names their connection as the project's
    settings show it, and says nothing of the platform's administrators."""
    factory = business_db_factory
    project, topic = await _room(factory, "Spent allowance on own")
    seat = await own_turns._seat(factory, project)
    async with factory() as session:
        team_id = (await session.get(Project, project)).team_id
        alice = await session.scalar(select(User).where(User.username == "alice"))
        instance = await session.scalar(
            select(AgentInstance).where(AgentInstance.project_id == project)
        )
        connection = AccountConnection(
            team_id=team_id,
            kind="model_service",
            name="Moark",
            base_url="https://api.moark.com",
            key="sealed",
            key_last4="DQYH",
        )
        session.add(connection)
        await session.flush()
        session.add(
            OwnAgent(
                instance_id=instance.id,
                owner_user_id=alice.id,
                harness="claude-code",
                account_connection_id=connection.id,
            )
        )
        await session.commit()
    broker = InProcessBroker()
    monkeypatch.setattr(hook_steps, "get_broker", lambda: broker)
    chat = ChatService(
        session_factory=factory,
        base_system_prompt="You are Cheese.",
        workspace_root=str(tmp_path),
        compute=stub_compute(),
        work_runner=AgentWorkRunner(broker),
    )
    chat.live.session_route[topic] = OWN_ROUTE
    work = uuid.uuid4()
    for event in (
        AgentToolUse(
            name="Bash", input={"command": "true"}, agent_handle=seat, session_id="s"
        ),
        AgentResult(
            text=ALLOWANCE_SPENT, session_id="s", is_error=True, agent_handle=seat
        ),
    ):
        await chat.hook_events.accept(project, topic, work, event, None, False, True)

    async with factory() as session:
        blocks = await BlockRepository(session).list_for_topic(topic)
    failed = [
        b
        for b in blocks
        if b.author_type == AuthorType.platform
        and (b.meta or {}).get("event_type") == "turn_failed"
    ]
    assert failed, [(b.author_type, b.content) for b in blocks]
    line = failed[-1].content
    assert "Moark" in line, line
    assert "平台" not in line, line
    assert failed[-1].meta["code"] == "own_out_of_credit"
