"""A move from a place recorded as the deployment's session host says so,
whatever that computer is now, so its conversation is laid down on no
member's computer but the one holding the subscription login it runs on
(`session_restore.may_land`)."""

from types import SimpleNamespace

from app.domain.agent.session_move import host_move


def _row(location):
    return SimpleNamespace(
        resume_token="conversation",
        abandoned_at=None,
        runtime_location=location,
        agent_handle="cheese",
    )


def test_a_conversation_that_ran_on_the_session_host_is_known_to_have():
    move = host_move(
        _row({"device_id": "old-host", "resource_id": "r", "on_session_host": True}),
        center="laptop",
        resource="r",
    )
    assert move is not None and move.from_session_host


def test_one_still_where_a_failed_move_left_it_is_known_to_have_too():
    move = host_move(
        _row(
            {
                "device_id": "laptop",
                "resource_id": "r",
                "on_session_host": False,
                "conversation_on": ["old-host", "r"],
                "conversation_on_session_host": True,
            }
        ),
        center="laptop",
        resource="r",
    )
    assert move is not None and move.from_session_host


def test_one_from_a_persons_own_computer_is_not():
    move = host_move(
        _row({"device_id": "laptop", "resource_id": "r", "on_session_host": False}),
        center="other-laptop",
        resource="r",
    )
    assert move is not None and not move.from_session_host


def test_one_whose_row_was_written_before_that_was_recorded_may_have():
    """A row last written before the platform recorded where a conversation
    ran: it may have run on the session host, so it is not known not to
    have."""
    move = host_move(
        _row({"device_id": "old-host", "resource_id": "r", "channel": "central"}),
        center="laptop",
        resource="r",
    )
    assert move is not None and move.from_session_host is None
