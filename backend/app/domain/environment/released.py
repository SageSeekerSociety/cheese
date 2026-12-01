"""Telling what sits above this domain that environments were let go.

A computer may be kept connected only because an environment is placed on it
(`device.credential_host`, ``Use.placed``); once that environment is released
or deleted, and no session is attached to it any more, the computer is to be
let go at once. The code that lets an environment go is spread over several
domains below the one that holds the machines' links (`machine`'s lifecycle
and reaper, ``agent_session.attachment``, a room's deletion), each committing
on its own. So the environment's own tables say when it happened: a commit
that released or deleted an environment, moved one to another machine, or
ended an attachment runs what was installed here (`install`) once it is
committed, outside its transaction.

What is installed decides what that commit freed; it is told only that it
may have freed something. A commit rolled back runs nothing. ``agent``
installs it at startup (`owner_login.let_go_when_environments_released`),
the way it hands the device hub in elsewhere (`device.disconnect`).
"""

from collections.abc import Callable

from sqlalchemy import Delete, event, inspect
from sqlalchemy.ext.asyncio import AsyncEngine, async_session
from sqlalchemy.orm import ORMExecuteState, Session

from app.domain.environment.models import RELEASED, Environment, EnvironmentAttachment

_LET_GO = "environment.let_go_in_transaction"

_installed: Callable[[AsyncEngine], None] | None = None


def install(run: Callable[[AsyncEngine], None] | None) -> None:
    """Run ``run`` after each commit that let an environment go, with the
    engine that commit went through (module doc); None runs nothing."""
    global _installed
    _installed = run


def _lets_go(session: Session) -> bool:
    return any(
        isinstance(row, (Environment, EnvironmentAttachment)) for row in session.deleted
    ) or any(
        isinstance(row, Environment) and _released_or_moved(row)
        for row in session.dirty
    )


def _released_or_moved(row: Environment) -> bool:
    attrs = inspect(row).attrs
    return attrs.device_id.history.has_changes() or RELEASED in (
        attrs.status.history.added or ()
    )


@event.listens_for(Session, "after_flush")
def _note_flushed(session: Session, _context) -> None:
    if _lets_go(session):
        session.info[_LET_GO] = True


@event.listens_for(Session, "do_orm_execute")
def _note_statement(state: ORMExecuteState) -> None:
    # A Core DELETE leaves the unit of work empty: ``after_flush`` does not
    # see it, and which rows it reached is not known here. No Core UPDATE
    # releases or moves an environment; those go through the ORM.
    statement = state.statement
    # An ORM statement names an annotated copy of the table: match its name.
    table = getattr(getattr(statement, "table", None), "name", None)
    if isinstance(statement, Delete) and table in (
        Environment.__tablename__,
        EnvironmentAttachment.__tablename__,
    ):
        state.session.info[_LET_GO] = True


@event.listens_for(Session, "after_commit")
def _committed(session: Session) -> None:
    # A released savepoint commits nothing another connection can read.
    if session.in_nested_transaction():
        return
    if not session.info.pop(_LET_GO, False) or _installed is None:
        return
    # The engine the commit went through, not one this process built once:
    # what runs next reads what this commit wrote, on this commit's event
    # loop (a process that enters the app more than once, as the test suite
    # does, has an engine per loop).
    proxy = async_session(session)
    if proxy is not None and isinstance(proxy.bind, AsyncEngine):
        _installed(proxy.bind)


@event.listens_for(Session, "after_transaction_end")
def _forget(session: Session, transaction) -> None:
    # A rollback, or a session closed with its transaction open, lets nothing
    # go; a savepoint ending leaves what the transaction did before it.
    if transaction.parent is None:
        session.info.pop(_LET_GO, None)
