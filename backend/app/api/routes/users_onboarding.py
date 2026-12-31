"""The new-user guide's last step: the answers become the person's project.

The guide (`frontend/src/views/welcome/`) asks what someone mainly uses the
platform for and what they want to get done first, and shows the project taking
shape as they answer. Inviting people and moving the AI teammate onto another
computer happen inside the project, where they are needed. "建好项目" sends the
answers here in one request:

* the role and school or employer go on the account, where every AI teammate
  reads them on the roster (`app/domain/user/about.py`);
* the project is made with what they want to do as its brief, which every AI
  teammate reads too (`ProjectService.create`, ``intent``);
* the person is alone in it, so they become the project's default reviewer and
  their first task starts without stopping to ask who reviews it;
* `onboarded_at` is stamped the first time, so the guide is not shown again on
  any device. Opening it again from the help menu makes another project.

Every finish also makes the person a member of the platform's 「新手题」 board
(`app.domain.onboarding.starters`), so it sits in their sidebar; the guide's
second question sends them there to pick a starter. With ``to_starters`` the
finish makes no project at all: they take one on the board.

The page picks the project id once per pass through the guide, so a retry after
a lost answer finishes the same project instead of making a second one.

Ordering. This module sorts after the `users` package, so its router mounts
after that package's. `POST /users/me/onboarding` has two segments under
`/users`, and no earlier POST route has that shape, so nothing registered before
it can shadow it.
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.response import ok, typed_response
from app.api.write_access import ROUTE_DECIDES
from app.auth.checker import require_auth_user
from app.auth.core import AuthUserInfo
from app.core.errors import BadRequestError, NotFoundError
from app.db.session import get_db
from app.domain.agent_instance.adapters import default_teammate
from app.domain.agent_instance.services import AgentInstanceService
from app.domain.living_doc.overview import seed_overview
from app.domain.onboarding.starters import join_board
from app.domain.project.protection import BRANCH_PROTECTION_KEY
from app.domain.project.services import ProjectService
from app.domain.usage import referrals
from app.domain.user.about import WorkRole, record_guide_answers

# The signed-in user answers for themselves and makes their own project:
# `require_auth_user` is the whole check.
router = APIRouter(prefix="/users", tags=["Users"], dependencies=[ROUTE_DECIDES])


class OnboardingIn(BaseModel):
    #: The project to make; not used with ``to_starters``.
    project_id: uuid.UUID | None = None
    project_name: str = Field(default="", max_length=200)
    #: What they want to get done first; the project's brief.
    intent: str = Field(default="", max_length=2000)
    work_role: WorkRole | None = None
    organization: str | None = Field(default=None, max_length=100)
    #: Make no project: the person goes to the starters' board and takes one
    #: there.
    to_starters: bool = False


class OnboardingOut(BaseModel):
    #: The project made; None with ``to_starters``.
    project_id: uuid.UUID | None
    root_topic_id: uuid.UUID | None
    #: The 「新手题」 board, which the person is now a member of.
    space_id: int
    #: Each starter's 题目 on that board, by the welcome page's name for it: the
    #: page opens the one the person clicked.
    starters: dict[str, int]
    #: The stored name of the project's default teammate, the one an ``@名字``
    #: in a message is matched against on the roster (``expand_mention_names``):
    #: the page writes the first request to it, and a name nobody on the roster
    #: carries would leave that request unanswered. None without a project.
    teammate: str | None


@router.post(
    "/me/onboarding",
    summary="Finish the new-user guide: save the answers and make the project",
    **typed_response(OnboardingOut),
)
async def finish_onboarding(
    payload: OnboardingIn,
    auth_user: AuthUserInfo = Depends(require_auth_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    user = await record_guide_answers(
        session,
        auth_user.user_id,
        work_role=payload.work_role,
        organization=payload.organization,
    )
    if user is None:
        raise NotFoundError()

    space_id, starters = await join_board(session, user.id)
    project = None
    teammate = None
    if not payload.to_starters:
        if payload.project_id is None or not payload.project_name.strip():
            # i18n-exempt: the guide always sends both; only a hand-made request lacks them
            raise BadRequestError("project_id and project_name are required")
        projects = ProjectService(
            session, default_teammate=default_teammate, overview=seed_overview
        )
        project = await projects.create(
            name=payload.project_name,
            owner_handle=user.username,
            intent=payload.intent,
            project_id=payload.project_id,
        )
        await projects.lock_settings(project)
        settings = {**(project.settings or {})}
        rules = settings.get(BRANCH_PROTECTION_KEY)
        settings[BRANCH_PROTECTION_KEY] = {
            **(rules if isinstance(rules, dict) else {}),
            "default_reviewer": user.username,
        }
        project.settings = settings
        teammate = (
            await AgentInstanceService(session).for_project(project)
        ).display_name

    if user.onboarded_at is None:
        user.onboarded_at = datetime.now(UTC)
    # An invited newcomer's first project pays their 50 credits; anyone else's
    # finish leaves the invitation ledger alone.
    await referrals.on_onboarded(session, user.id)
    # The page opens the project as soon as this answer arrives; the
    # request-scoped commit would land only after the response is sent.
    await session.commit()
    return ok(
        OnboardingOut(
            project_id=project.id if project else None,
            root_topic_id=project.root_topic_id if project else None,
            space_id=space_id,
            starters={key: task_id for key, task_id in starters.items()},
            teammate=teammate,
        ).model_dump(mode="json")
    )
