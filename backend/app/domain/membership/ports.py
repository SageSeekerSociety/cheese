"""本包够不着的那件事，写在这里由调用方递进来。

名册有两个来源（`roster.py`）：人的授权行、这个项目里的队友。前一个本包自己读得出，
后一个在第 5 层的 `agent_instance` 里（`docs/manual/dev/architecture.md` 的层表），
本包在第 2 层够不着。所以本包把这一次读写成自己的口子，实现留在那个包里
（`app/domain/agent_instance/adapters.py` 的 `project_team`），谁在门口谁递进来 ——
和 `topic/ports.py` 的 `RoomTeammate`、`project/ports.py` 的 `DefaultTeammate` 同一
条规矩：口子按消费者分开写，实现按提供者放。

The provider returns rows declared here (``TeammateSeat``), with activity and
member provenance attached. Provenance supplies prompt context; it does not
hide teammates from the roster.

口子上的列写的是「一列东西」（``Sequence[object]``），不是 ``list[TeammateSeat]``：
`topic` 和 `topic_membership` 各写了一份同名同形的口子，三份之间只递不读，写死行类型
的话那两份就得 import 本包（或者反过来），而 `topic_membership` 与本包之间本来就有一
条靠延迟 import 绕开的环。行类型由**读它的那一处**认下来：`roster.py` 里那一下 cast。
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class TeammateSeat:
    """一个队友在名册上的那一行。

    ``seat`` 和 ``session_handle`` 是两个不同的 handle：前者是它**坐在名册上**、
    被别人 @ 到的那个（``identity.handles.agent_instance_handle``），后者是它自己
    在会话键和记忆池上用的那个。名册给出的是前者。
    """

    #: 席位 handle：@ 到的、通知到的、名册上写的就是它。
    seat: str
    #: 队友自己的 handle（``AgentInstance.handle``）。
    session_handle: str
    name: str
    #: ``default`` 时这个名字还是出厂那个，界面按读者语言显示（``NameSource``）。
    name_source: str
    #: 已停用的队友仍在名册上（它在接手的房间里照常工作），只是派新活的地方不该再
    #: 列出来。
    active: bool
    #: 是不是这个项目的默认队友：一间没有 AI 席位的老房间会落到谁身上（见
    #: `roster.py` 的 ``Member.project_default``）。
    is_default: bool = False
    #: 成员自己的 agent（#2991）：归谁。
    owner_handle: str | None = None
    #: 用团队连接的队友：不是谁的助理，任何房间里有人 @ 它就入座，私密频道也不要求
    #: 添加人在场（``agent_instance.own.on_team_connections``）。
    team_connection: bool = False


class ProjectTeam(Protocol):
    """这个项目里坐着的队友，按出生先后排好。

    The provider omits inactive member-owned teammates. Other project teammates
    retain their activity state for existing rooms. Member provenance travels
    with each row as prompt context.
    """

    async def __call__(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> Sequence[object]: ...
