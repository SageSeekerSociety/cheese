"""Whether a transaction of ours sits open on a table while a machine is asked.

A session that read a row and then waits on a machine without ending its
transaction stays ``idle in transaction`` for the whole wait, holding an
AccessShareLock on every table it read. A migration's ACCESS EXCLUSIVE on that
table queues behind it, and a run of such waits overlapping one another kept a
deploy from ever getting the lock (#5507). A fake machine calls
:func:`parked_on` at the moment it is asked; an empty answer is the rule kept.
"""

from sqlalchemy import text

#: The tables a machine's own record lives in, whose migrations #5507 starved.
MACHINE_TABLES = ("device", "hosted_device", "claude_logins")


async def parked_on(factory, tables=MACHINE_TABLES) -> list[str]:
    """The ``tables`` some other session of this database holds a lock on while
    idle inside a transaction, read from a session of its own."""
    async with factory() as probe:
        rows = await probe.execute(
            text(
                "select distinct c.relname from pg_stat_activity a"
                " join pg_locks l on l.pid = a.pid"
                " join pg_class c on c.oid = l.relation"
                " where a.datname = current_database()"
                "   and a.state = 'idle in transaction'"
                "   and a.pid <> pg_backend_pid()"
                "   and c.relname = any(:tables)"
            ),
            {"tables": list(tables)},
        )
        found = sorted(row[0] for row in rows)
        await probe.rollback()
    return found
