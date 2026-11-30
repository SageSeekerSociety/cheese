"""这个项目里有谁——一张名册，队友也在上面。

「谁在这个项目里」以前有两个答案：``ProjectMember``（只有人）与房间的
``topic_memberships``（人加 agent 的席位）。读名册的每一条路走的都是前一个，于是一个
agent 在项目里列不出另一个 agent——结论 12 那句「不同 handle 之间只走 chat，agent
对 agent 也是」在代码上没有输入：列不出来的东西 @ 不到，也就发不出那条 chat。

``ProjectMember`` 仍然是**人的授权行**，席位仍然是席位。它们不是两份名册，是同一张
名册的两个**来源**——所以读法只有一个，就是下面的 :func:`roster`。谁要问「这个项目
里有谁」，问它；谁要自己把两边拼一次，那就是第二份声明（I4a），而两份声明的差别只
会在某一个读者身上显出来：以前显在 agent 身上，人看不见。

项目里没有角色：人按 ``source`` 分所有者、团队成员、外部成员，队友的席位本身就是
授权（概念 1.2）。
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.request_facts import recall, remember
from app.domain.identity.services import IdentityService
from app.domain.membership.ports import ProjectTeam, TeammateSeat
from app.domain.membership.repositories import MemberRepository
from app.domain.project.services import ProjectService


@dataclass(frozen=True)
class Member:
    """名册上的一行：一个 handle，加上它是怎么在这个项目里的（``source``）。

    ``handle`` 对队友来说是它**坐在名册上**的那个 handle（``agent_instance_handle``），
    不是它记忆池的 key：@ 到的、通知到的、席位上写的都是前者，名册给出第二个名字就等
    于给出一个 @ 不动的名字。
    """

    handle: str
    name: str
    # 这一行是不是一个 agent：判据是它背后的 user 带不带 ``AgentBinding``，从来不是
    # handle 长什么样（I9），也不是「它是不是本项目的实例」——后者会把一个有授权行
    # 但不是本项目实例的 agent-user 判成人，而房间名册对同一个 handle 答 agent，于是
    # 同一个事实又有了两份声明（I4a）。本项目的实例另外给出 ``active`` 与
    # ``project_default``，那两列只有实例答得出。
    agent: bool = False
    avatar_id: int | None = None
    # False = 已停用的队友：名册上还有它（它在已经接手的房间里照常工作），只是派新
    # 活的地方不该再列出来。人恒为 True。
    active: bool = True
    # 这一行是不是这个项目的**默认**队友，也就是一间没有 AI 席位的老房间会落到谁
    # 身上（``topic_membership/services.py._project_agent_seat`` 读的就是它）。名册
    # 上「第一个带 AI 标的」不是这个答案：那是建得最早的那一位，而停用默认队友时
    # 默认会改判给另一位，于是两者必然不同——界面照前者写名字，答话的是后者。人恒
    # 为 False。
    project_default: bool = False
    # 人怎么在这里的：``owner`` 项目所有者、``team`` 所属团队的成员、``external``
    # 接受邀请进来的外部成员（界面上带「外部」标记）。队友是 ``agent``，或者有座位
    # 行时为空。
    #
    # 「怎么来的」不是「怎么走的」：``team`` 那一行是读时从小队继承的，他在小队里就
    # 一直有；他自己按下「退出项目」之后这一行整个消失，而小队里那一下没变
    # （``ProjectMemberExclusion``）。
    source: str | None = None
    team_id: int | None = None
    # The handle of that team, which the row's 「来自团队」 link goes to.
    team_handle: str | None = None
    # That team's name, which the link reads.
    team_name: str | None = None
    created_at: str | None = None
    # A teammate's own handle, the one its sessions and turns are keyed by and a
    # message's recipient names (``AgentInstance.handle``). The row is found by
    # it wherever only that handle is known.
    instance_handle: str | None = None
    # A teammate's ``name_source``: ``default`` while it still carries the name
    # it was born with, which a screen shows in its reader's language.
    name_source: str | None = None
    # A personal agent's owner; conversation is open to the team.
    owner_handle: str | None = None
    # A teammate on a team connection: nobody's assistant, so naming it in any
    # room seats it, a private channel included (``TeammateSeat.team_connection``).
    team_connection: bool = False

    def as_dict(self) -> dict:
        """读名册的调用方拿到的那一行。

        键与字段同名，缺省的几个（``source``/``team_id``/``team_handle``/``team_name``/
        ``created_at``/``instance_handle``）为空时不出现。
        """
        row: dict = {
            "handle": self.handle,
            "name": self.name,
            "agent": self.agent,
            "avatar_id": self.avatar_id,
            "active": self.active,
            "project_default": self.project_default,
        }
        if self.source is not None:
            row["source"] = self.source
        if self.team_id is not None:
            row["team_id"] = self.team_id
        if self.team_handle is not None:
            row["team_handle"] = self.team_handle
        if self.team_name is not None:
            row["team_name"] = self.team_name
        if self.created_at is not None:
            row["created_at"] = self.created_at
        if self.instance_handle is not None:
            row["instance_handle"] = self.instance_handle
        if self.name_source is not None:
            row["name_source"] = self.name_source
        if self.owner_handle is not None:
            row["owner_handle"] = self.owner_handle
        if self.team_connection:
            row["team_connection"] = True
        return row


# Semantic dependencies of people, exclusions, bindings and the ProjectTeam
# port. Include identity-map reads (notably Project and Team), not just SQL
# emitted on a cache miss. The provider's seat fields depend on own_agents too.
_ROSTER_TABLES = frozenset(
    {
        "projects",
        "project_members",
        "project_member_exclusions",
        "user",
        "user_profile",
        "avatar",
        "team",
        "team_user_relation",
        "agent_bindings",
        "agent_instances",
        "own_agents",
    }
)


async def roster(
    session: AsyncSession, project_id: uuid.UUID, *, team: ProjectTeam
) -> tuple[Member, ...]:
    """这个项目的名册：人在前，队友在后，每一行是一个 handle 加它的角色。

    人这一半来自 ``ProjectRepository.people``（授权行、所有者、小队带进来的人），队
    友这一半来自这个项目的 agent 实例。一个队友也可能有自己的授权行（``MemberService
    .add`` 是平台给它放座位的原语），那也仍然只是一行：授权行给出角色，实例给出名字
    和启用与否。

    ``agent`` 这一列由 binding 答（``IdentityService.agents_among``），不是由「这一行
    是不是本项目的实例」答：有授权行而实例建在别处的队友照样是 agent，房间名册对它
    答的也是 agent。

    队友那几行还带着「是不是这个项目的默认队友」：一间没有 AI 席位的老房间落到谁身
    上由它决定，而这张表是界面唯一能知道那是谁的地方。

    名册上少一个人还有第三个来路：**他退出了这个项目**。队友的身份是小队给的，读时
    继承，所以「退出项目」不改小队，而是记在 ``ProjectMemberExclusion`` 上，这里要
    认它 —— 不认的话他在名册上照样有一行 ``source == 'team'``，而那句话说的是他还在
    这个项目里。所有者不在其内：排除说的是「小队带来的人不在这儿」，所有者是另一条
    来路（他也走不了 ``leave``），而且一个退出过项目的人后来接手了它照样是所有者。

    队友那一半由调用方递进来的 ``team`` 读（`ports.py` 的 ``ProjectTeam``）：实例和
    它们在项目里该不该在列，都是第 5 层 ``agent_instance`` 的一行，本包够不着。
    """
    # A cache hit must not skip the autoflush the SELECT would have triggered.
    if session.autoflush:
        await session.flush()
    key = ("roster", project_id, team)
    found, members = recall(session, key)
    if found:
        return members
    members = await _read_roster(session, project_id, team=team)
    remember(session, key, members, tables=_ROSTER_TABLES)
    return members


async def _read_roster(
    session: AsyncSession, project_id: uuid.UUID, *, team: ProjectTeam
) -> tuple[Member, ...]:
    projects = ProjectService(session)
    project = await projects.get(project_id)
    rows = [
        Member(
            handle=person["handle"],
            name=person["name"],
            avatar_id=person["avatar_id"],
            source=person.get("source"),
            team_id=person.get("team_id"),
            team_handle=person.get("team_handle"),
            team_name=person.get("team_name"),
            created_at=person.get("created_at"),
        )
        for person in await projects.people(project_id)
    ]
    excluded = await MemberRepository(session).excluded_handles(project_id)
    if excluded:
        owner = project.owner_handle if project is not None else None
        rows = [
            row for row in rows if row.handle not in excluded or row.handle == owner
        ]
    # Existing seats and project teammates not yet seated share this roster;
    # the ProjectTeam port supplies teammate state and member provenance.
    # 行类型在这里认下来：口子上写的是「一列东西」（`ports.py` 里说了为什么），
    # 递回来的每一行都是本包声明的 ``TeammateSeat``，唯一的实现也是照它填的。
    seats = cast("Sequence[TeammateSeat]", await team(session, project_id))
    seat_handles = {seat.seat for seat in seats}
    binding_tables = frozenset({"user", "agent_bindings"})
    for sh in seat_handles:
        remember(session, ("is_agent", sh), True, tables=binding_tables)
    # 授权行那一半里也坐着 agent：``MemberService.add`` 是平台给队友放座位的原语，
    # 而队友的实例不一定建在这个项目里。谁是 agent 由 binding 答，连同本项目队友席位
    # 一次问完整张表，同请求后续按房间查 `addressable_agent_handles` 直接命中缓存。
    row_handles = [row.handle for row in rows if row.handle not in seat_handles]
    agents = (
        await IdentityService(session).agents_among(row_handles)
        if row_handles
        else set()
    ) | seat_handles
    # An AI teammate's seat row came back marked ``external`` with the people's
    # rows; it is a teammate, not an outside person.
    rows = [
        replace(row, agent=True, source=None) if row.handle in agents else row
        for row in rows
    ]
    at = {row.handle: index for index, row in enumerate(rows)}
    for seat in seats:
        index = at.get(seat.seat)
        if index is None:
            rows.append(
                Member(
                    handle=seat.seat,
                    name=seat.name,
                    agent=True,
                    active=seat.active,
                    project_default=seat.is_default,
                    source="agent",
                    instance_handle=seat.session_handle,
                    name_source=seat.name_source,
                    owner_handle=seat.owner_handle,
                    team_connection=seat.team_connection,
                )
            )
            at[seat.seat] = len(rows) - 1
            continue
        # 已经有授权行的队友：角色照授权行，名字和启用与否照实例——座位账号的昵称是
        # 建号时写死的常量，拿它当名字会让每个队友都叫「芝士」。
        held = rows[index]
        rows[index] = Member(
            handle=held.handle,
            name=seat.name,
            agent=True,
            avatar_id=held.avatar_id,
            active=seat.active,
            project_default=seat.is_default,
            source=held.source,
            team_id=held.team_id,
            team_handle=held.team_handle,
            team_name=held.team_name,
            created_at=held.created_at,
            instance_handle=seat.session_handle,
            name_source=seat.name_source,
            owner_handle=seat.owner_handle,
            team_connection=seat.team_connection,
        )
    return tuple(rows)


async def people_in_project(
    session: AsyncSession, project_id: uuid.UUID, *, team: ProjectTeam
) -> list[str]:
    """Human handles in ``project_id`` (same order and rules as ``[m.handle for m
    in await roster(...) if not m.agent]``), without querying ``agent_instances``
    or ``own_agents`` when the full roster is not already cached."""
    if session.autoflush:
        await session.flush()
    found_roster, cached_roster = recall(session, ("roster", project_id, team))
    if found_roster:
        return [m.handle for m in cached_roster if not m.agent]
    people_key = ("project_people_handles", project_id)
    found_people, cached_people = recall(session, people_key)
    if found_people:
        return list(cached_people)
    projects = ProjectService(session)
    project = await projects.get(project_id)
    people_rows = await projects.people(project_id, include_team_info=False)
    excluded = await MemberRepository(session).excluded_handles(project_id)
    if excluded:
        owner = project.owner_handle if project is not None else None
        people_rows = [
            p
            for p in people_rows
            if p["handle"] not in excluded or p["handle"] == owner
        ]
    external_handles = [
        p["handle"] for p in people_rows if p.get("source") == "external"
    ]
    agents = (
        await IdentityService(session).agents_among(external_handles)
        if external_handles
        else set()
    )
    out = [p["handle"] for p in people_rows if p["handle"] not in agents]
    remember(session, people_key, tuple(out), tables=_ROSTER_TABLES)
    return out


async def roster_rows(
    session: AsyncSession, project_id: uuid.UUID, *, team: ProjectTeam
) -> list[dict]:
    """:func:`roster` 的同一次读，给还按 ``list[dict]`` 传名册的那几条路。

    @ 解析、prompt 渲染、通知寻址一路传的都是行字典（``m["handle"]`` / ``m["name"]``），
    它们是**渲染**这张表，不是再读一次「项目里有谁」——所以这里只是同一次读的一个形
    状，不是第二个出处。
    """
    return rows_of(await roster(session, project_id, team=team))


def rows_of(members: Sequence[Member]) -> list[dict]:
    """:func:`roster_rows` for a caller already holding the :func:`roster` read."""
    return [member.as_dict() for member in members]
