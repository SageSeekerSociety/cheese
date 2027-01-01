"""Project request/response schemas (Pydantic v2)."""

import uuid
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Mapped

from app.domain.project.models import AiMode, DocEditPolicy, ProjectAvatarKind
from app.domain.shell_catalog import ShellOut


class ProjectCreate(BaseModel):
    # Chosen by the client once per creation and sent again on each retry, so a
    # retry after a failure finishes the same project instead of starting another.
    id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=200)
    ai_mode: AiMode = AiMode.collaborative
    # The agent type the project's default 芝士 wears. Stored on that agent, not
    # on the project: the persona is one of the type's properties, and the
    # project only says which agent is the default.
    agent_type: str | None = None
    agent_name: str | None = Field(default=None, min_length=1, max_length=64)
    # 项目归团队 (v4): the shared team this project belongs to. Omitted → the
    # owner's personal team is resolved server-side.
    team_id: int | None = None
    # Retired: a project from a task is made by starting the task
    # (``POST /tasks/{id}/participations/*``), the one way in. Still read so a
    # page from before that change is refused out loud instead of getting a
    # project that is not the task's (``create_project``).
    external_task_id: int | None = None
    forge_kind: Literal["forgejo", "github_app"] = "forgejo"
    # 建项目时问的那一句「你打算做什么」（#946 片 C）。可选：空串就是没问过或
    # 用户跳过了，那时新生房间里什么都不写——房间靠它自己的起手区块顶上。
    intent: str = Field(default="", max_length=2000)


class AvatarColumns(Protocol):
    """A project row as far as its avatar goes."""

    avatar_kind: Mapped[str | None]
    avatar_glyph: Mapped[str | None]
    avatar_hue: Mapped[int | None]
    avatar_image_id: Mapped[int | None]


class ProjectAvatarOut(BaseModel):
    """What a project's tile shows. ``kind`` null is the default tile: letters
    from the name. ``hue`` null is the colour derived from the id."""

    kind: ProjectAvatarKind | None = None
    #: The icon's name, the emoji or the text; null for the default and an image.
    glyph: str | None = None
    hue: int | None = None
    #: The uploaded picture (`/avatars/{image_id}`) when ``kind`` is ``image``.
    image_id: int | None = None

    @classmethod
    def of(cls, project: AvatarColumns) -> "ProjectAvatarOut":
        return cls(
            kind=ProjectAvatarKind(project.avatar_kind)
            if project.avatar_kind
            else None,
            glyph=project.avatar_glyph,
            hue=project.avatar_hue,
            image_id=project.avatar_image_id,
        )


class ProjectNameIn(BaseModel):
    """A new name for a project, held to what a new project's name is."""

    name: str = Field(min_length=1, max_length=200)


class ProjectNameOut(BaseModel):
    """A project's name after a rename."""

    id: uuid.UUID
    name: str


class ProjectAvatarIn(BaseModel):
    """Replace a project's avatar; every field left out goes back to the default."""

    kind: ProjectAvatarKind | None = None
    glyph: str | None = Field(default=None, max_length=64)
    hue: int | None = None
    image_id: int | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    #: Its name in addresses: `/projects/<slug>/...`.
    slug: str
    owner_handle: str | None
    team_id: int | None = None
    #: The owning team's handle, which links to the team go by. Filled by the
    #: route, like ``shell``: it lives on the team, not on the project row.
    team_handle: str | None = None
    #: The owning team's display name, filled with ``team_handle``.
    team_name: str | None = None
    external_task_id: int | None = None
    ai_mode: AiMode
    doc_edit_policy: DocEditPolicy = DocEditPolicy.suggest_human_edited
    intent: str = ""
    root_topic_id: uuid.UUID | None
    created_at: datetime
    #: Set while the owner has the project archived; the client shows the
    #: archived state instead of the workspace.
    archived_at: datetime | None = None
    #: The 壳 in force for this project, already resolved (项目-level setting →
    #: 赛题 override → 项目集 → default). The frontend renders what it is told and
    #: keeps no copy of the catalog, so a 壳 added server-side reaches the
    #: browser without a frontend release. None only on a payload built without
    #: a session; every route fills it.
    shell: ShellOut | None = None
    #: What the project's tile shows. Filled by the route, like ``shell``.
    avatar: ProjectAvatarOut | None = None


class StartStepsOut(BaseModel):
    """What the new-user guide needs to know about the caller
    (`GET /projects/{id}/start-steps`)."""

    #: They handed 芝士 something in this project.
    asked: bool
    #: An AI teammate replied where they asked.
    answered: bool
    #: A delivery was accepted into the project.
    accepted: bool
    #: They have accepted a delivery themselves in some project: past the first
    #: steps, so the panel is not shown to them.
    learned: bool


class CommitCredit(BaseModel):
    """Who a project's deliveries are credited to, as `credit_mode` reads it."""

    mode: str


class CommitCreditUpdate(BaseModel):
    """Who a project's deliveries are credited to (`identity.CREDIT_MODES`)."""

    mode: Literal["owner", "agent"]


class ProjectDefaultModelUpdate(BaseModel):
    """The project main model; null clears it (「自动」)."""

    model: str | None = None


class ProjectDocEditPolicyOut(BaseModel):
    """How AI teammates' edits to this project's documents take effect."""

    mode: DocEditPolicy


class ProjectDocEditPolicyUpdate(BaseModel):
    """Update how AI teammates' edits to this project's documents take effect."""

    mode: DocEditPolicy
