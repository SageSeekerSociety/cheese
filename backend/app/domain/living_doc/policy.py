"""Project-level policy for how AI teammates' edits to living documents land.

A project chooses one of three modes (`DocEditPolicy`):
- ``suggest_human_edited`` (default): edits to documents created by an AI
  teammate (or blank platform documents drafted by AI) that no person has ever
  edited apply directly and record version history; edits to documents created
  or edited by a person become suggestions waiting for acceptance.
- ``always_suggest``: every AI edit to an existing document becomes a
  suggestion waiting for acceptance.
- ``always_direct``: AI edits apply directly and record version history unless
  the AI explicitly asks to suggest.

A person's own edits are never turned into suggestions by this setting.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.identity.services import IdentityService
from app.domain.living_doc.models import Document, DocumentVersion
from app.domain.project.models import DocEditPolicy
from app.domain.project.services import ProjectService


async def document_has_human_edits(session: AsyncSession, doc: Document) -> bool:
    """Whether a person created ``doc`` or authored any recorded version of it.

    A document created by a person has ``drafted_by is None`` and
    ``created_by is not None`` (when an AI creates a document during a person's
    turn, ``drafted_by`` records the AI seat alongside ``created_by``). A
    platform-created container (a task's living document or a project overview)
    has both ``created_by`` and ``drafted_by`` as None; it counts as
    human-edited only once a person records a version in ``document_versions``.
    """
    if doc.drafted_by is None and doc.created_by is not None:
        return True
    actors = [
        actor
        for actor in await session.scalars(
            select(DocumentVersion.actor)
            .where(DocumentVersion.document_id == doc.id)
            .distinct()
        )
        if actor and actor != "system"
    ]
    if not actors:
        return False
    agents = await IdentityService(session).agents_among(actors)
    return any(actor not in agents for actor in actors)


async def doc_edit_policy_of(
    session: AsyncSession, doc: Document
) -> DocEditPolicy | None:
    """The document edit policy of ``doc``'s project, or None when ``doc`` does
    not belong to a project."""
    if doc.project_id is None:
        return None
    project = await ProjectService(session).get(doc.project_id)
    if project is None:
        return DocEditPolicy.suggest_human_edited
    return DocEditPolicy(project.doc_edit_policy)


async def requires_suggestion(
    session: AsyncSession,
    doc: Document,
    *,
    editor_is_agent: bool,
) -> bool:
    """Whether the project's ``doc_edit_policy`` requires an AI teammate's edit
    to ``doc`` to be submitted as a suggestion instead of writing directly."""
    if not editor_is_agent:
        return False
    policy = await doc_edit_policy_of(session, doc)
    if policy is None or policy == DocEditPolicy.always_direct:
        return False
    if policy == DocEditPolicy.always_suggest:
        return True
    return await document_has_human_edits(session, doc)


async def suggests_on_unsaved_human(
    session: AsyncSession,
    doc: Document,
    *,
    editor_is_agent: bool,
) -> bool:
    """Whether an agent write that is currently allowed directly must still
    switch to suggest mode (or be refused for whole-document writes) if the
    collaboration service holds unsaved human edits in its debounce window."""
    if not editor_is_agent:
        return False
    return await doc_edit_policy_of(session, doc) == DocEditPolicy.suggest_human_edited
