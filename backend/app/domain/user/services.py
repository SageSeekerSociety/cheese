import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Protocol

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.content_review import TextKind, review_text
from app.core.email import is_placeholder_email
from app.core.errors import NotFoundError, UnprocessableEntityError
from app.core.sentences import say
from app.domain.identity.handles import is_reserved_username
from app.domain.user.models import User, UserProfile, UserTeammateRemark
from app.domain.user.passwords import (
    check_password,
    hash_password,
    password_too_long,
)
from app.domain.user.ports import UserStatistics
from app.domain.user.repositories import (
    UserProfileRepository,
    UserRepository,
)
from app.domain.user.srp_verifier import srp_password_matches

USERNAME_MIN_LENGTH = 4
USERNAME_MAX_LENGTH = 32
_USERNAME_RE = re.compile(
    rf"[a-zA-Z0-9_-]{{{USERNAME_MIN_LENGTH},{USERNAME_MAX_LENGTH}}}"
)

NICKNAME_MAX_LENGTH = 50

# A nickname must carry at least one letter, digit or CJK ideograph, so that a
# name made only of punctuation or invisible characters cannot be saved.
_NICKNAME_MEANINGFUL_RE = re.compile(r"[0-9A-Za-z㐀-䶿一-鿿]")


async def user_by_handle(session: AsyncSession, handle: str) -> User | None:
    return await UserRepository(session).get_by_username(handle)


async def user_by_id(session: AsyncSession, user_id: int) -> User | None:
    """The live account with this id; None when there is none or it is closed."""
    return await UserRepository(session).get_by_id(user_id)


async def users_by_handle(
    session: AsyncSession, handles: Iterable[str]
) -> dict[str, User]:
    """handle -> 活着的 User 行；平台上没有（或已注销）的不在映射里。

    `faces_by_handle` 答「这个人叫什么、长什么样」，这里答「这个账号存不存在、
    什么时候注册的」——成员管理那份名单要把「死权限」（配置里写了、平台上没
    这个人）画出来。批量一条查询（`UserRepository.get_by_handles`，自带
    `deleted_at IS NULL`），不按 handle N+1。

    放在 user 域而不是调用方，和 ``faces_by_handle`` 是同一个理由：「账号存不
    存在」是 `User` 的事实，而判据（删掉的算不算）只写一份才不会两处各答一次。
    """
    wanted = {h for h in handles if h}
    if not wanted:
        return {}
    return await UserRepository(session).get_by_handles(sorted(wanted))


async def handle_is_taken(session: AsyncSession, handle: str) -> bool:
    """Whether a user or a team already holds ``handle`` — one namespace."""
    return await UserRepository(session).is_username_taken(handle)


def handle_is_available_shape(handle: str) -> bool:
    """A handle anyone may take: a username's alphabet, and no reserved name."""
    return is_valid_username(handle) and not is_reserved_username(handle)


async def handles_by_ids(
    session: AsyncSession, user_ids: Iterable[int]
) -> tuple[str, ...]:
    """用户 id -> handle，按传进来的顺序；查不到的那些不在里面。

    收件人在投递那一侧是 handle（I11），而社交那几处调用点手里是自己算出来的一组
    用户 id —— 申请的管理员名单、邀请人、被 @ 的那几个人。翻译只此一处：与
    ``user_by_handle`` 一样，账号叫什么是 `User` 的事实，而调用点自己拼一遍
    ``select(User.username)`` 就要各自再答一遍「删掉的账号算不算」。

    一次查完，不按人 N+1：一条讨论可以 @ 一屋子人。
    """
    ids = list(dict.fromkeys(int(i) for i in user_ids if int(i) > 0))
    users = await UserRepository(session).get_by_ids(ids)
    return tuple(users[i].username for i in ids if i in users)


async def usernames_by_ids(
    session: AsyncSession, user_ids: Iterable[int]
) -> dict[int, str]:
    """用户 id -> handle, keyed, for callers that need to look each one up."""
    users = await UserRepository(session).get_by_ids(list(set(user_ids)))
    return {uid: user.username for uid, user in users.items()}


class _Person(Protocol):
    """Just enough of an account to read the viewer's remark for it.

    ``Any`` because both shapes reach here: an ORM row (``Mapped[str]``, which
    is the descriptor at the class level) and a DTO or test fake holding a plain
    ``str``. What is read is always the value.
    """

    username: Any


async def remarks_for_viewer(
    session: AsyncSession, viewer_id: int | None, users: Mapping[int, _Person]
) -> dict[str, str]:
    """The viewer's own private names for ``users`` (id -> handle), one query.

    Lives here rather than beside the routes that first needed it: a remark is
    a user-domain fact, and the domain's own cards (``author_dto.page_names``)
    read it too — ``app.domain`` may not import ``app.api``.
    """
    if viewer_id is None or not users:
        return {}
    viewer = users.get(viewer_id)
    if viewer is None:
        viewer = await UserRepository(session=session).get_by_id(viewer_id)
    if viewer is None:
        return {}
    return await remarks_by_handles(
        session, viewer.username, (user.username for user in users.values())
    )


async def languages_by_ids(
    session: AsyncSession, user_ids: Iterable[int]
) -> dict[int, str | None]:
    """用户 id -> 他在界面上选的语言（没选过是 None），推送按它写。一次查完。"""
    users = await UserRepository(session).get_by_ids(list(set(user_ids)))
    return {uid: user.language for uid, user in users.items()}


async def language_of(session: AsyncSession, handle: str | None) -> str | None:
    """一个人界面上选的语言，按 handle 取；没这个人、或没选过，都是 None。

    平台自己想对模型说的话按它选：读中文的人说中文，读英文的人说英文。和
    :func:`languages_by_ids` 同一个字段——推送也是照它写给收件人的。
    """
    if not handle:
        return None
    user = await UserRepository(session).get_by_handle(handle)
    return user.language if user is not None else None


async def set_language(session: AsyncSession, user_id: int, language: str) -> bool:
    """记下这个人选的界面语言；账号不在了返回 False。取值由调用方先校验。"""
    user = await UserRepository(session).get_by_id(user_id)
    if user is None:
        return False
    user.language = language
    return True


async def timezones_by_ids(
    session: AsyncSession, user_ids: Iterable[int]
) -> dict[int, str | None]:
    """用户 id -> 他浏览器报上来的时区（没报过是 None），安静时段按它的钟点算。"""
    users = await UserRepository(session).get_by_ids(list(set(user_ids)))
    return {uid: user.timezone for uid, user in users.items()}


async def timezones_by_handles(
    session: AsyncSession, handles: Iterable[str]
) -> dict[str, str]:
    """handle -> 他浏览器报上来的时区；没报过的人不在结果里。"""

    users = await UserRepository(session).get_by_handles(list(set(handles)))
    return {handle: user.timezone for handle, user in users.items() if user.timezone}


REMARK_MAX_LENGTH = 32


async def remarks_by_handles(
    session: AsyncSession, viewer_handle: str | None, handles: Iterable[str]
) -> dict[str, str]:
    """target_handle -> ``viewer_handle`` 给这位队友打的备注；没打备注的不在结果里。

    按页一次查完，不按行 N+1。放在 user 域的 services，调用方（项目成员列表、
    频道名册、个人主页）不必越界去拿 ``UserTeammateRemark`` 模型。
    """
    if not viewer_handle:
        return {}
    wanted = {h for h in handles if h and h != viewer_handle}
    if not wanted:
        return {}
    rows = await session.execute(
        select(
            UserTeammateRemark.target_handle,
            UserTeammateRemark.remark,
        ).where(
            UserTeammateRemark.viewer_handle == viewer_handle,
            UserTeammateRemark.target_handle.in_(wanted),
        )
    )
    return {target: remark for target, remark in rows.all() if remark}


async def remark_for_handle(
    session: AsyncSession, viewer_handle: str | None, target_handle: str
) -> str | None:
    """``viewer_handle`` 给 ``target_handle`` 打的备注；没打备注或看自己时返回 None。"""
    if not viewer_handle or not target_handle or viewer_handle == target_handle:
        return None
    mapping = await remarks_by_handles(session, viewer_handle, [target_handle])
    return mapping.get(target_handle)


async def set_teammate_remark(
    session: AsyncSession,
    *,
    viewer_handle: str,
    target_handle: str,
    remark: str | None,
) -> str | None:
    """设置或清除 ``viewer_handle`` 对 ``target_handle`` 的个人备注。

    空白字符串或 None 表示清除备注（删掉那一行并返回 None）。
    """
    target = target_handle.strip()
    if not target or viewer_handle == target:
        raise UnprocessableEntityError(say("remarkNotYourOwn"))
    cleaned = (remark or "").strip()
    if not cleaned:
        await session.execute(
            delete(UserTeammateRemark).where(
                UserTeammateRemark.viewer_handle == viewer_handle,
                UserTeammateRemark.target_handle == target,
            )
        )
        await session.flush()
        return None
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise UnprocessableEntityError(say("remarkControlChars"))
    if len(cleaned) > REMARK_MAX_LENGTH:
        raise UnprocessableEntityError(say("remarkTooLong", max=REMARK_MAX_LENGTH))

    existing = await session.scalar(
        select(UserTeammateRemark).where(
            UserTeammateRemark.viewer_handle == viewer_handle,
            UserTeammateRemark.target_handle == target,
        )
    )
    now = datetime.now(UTC)
    if existing is None:
        session.add(
            UserTeammateRemark(
                viewer_handle=viewer_handle,
                target_handle=target,
                remark=cleaned,
                updated_at=now,
            )
        )
    else:
        existing.remark = cleaned
        existing.updated_at = now
    await session.flush()
    return cleaned


async def set_timezone(session: AsyncSession, user_id: int, timezone: str) -> bool:
    """记下这个人浏览器所在的时区；账号不在了返回 False。取值由调用方先校验。"""
    user = await UserRepository(session).get_by_id(user_id)
    if user is None:
        return False
    user.timezone = timezone
    return True


async def set_training_opt_out(
    session: AsyncSession, user_id: int, opted_out: bool
) -> User | None:
    """记下这个人是否拒绝把自己的内容用于模型训练、提供给合作方；账号不在了返回
    None。已经拒绝过的人再拒绝一次，保留第一次的时间：那是他提出的时间。"""
    user = await UserRepository(session).get_by_id(user_id)
    if user is None:
        return None
    if not opted_out:
        user.training_opted_out_at = None
    elif user.training_opted_out_at is None:
        user.training_opted_out_at = datetime.now(UTC)
    return user


async def lookup_account(session: AsyncSession, q: str) -> dict | None:
    """``{id, handle, name, avatar_id}`` for an exact username or email, or None.

    The id is what a team invitation names the person by."""
    found = await UserRepository(session).lookup_account(q)
    if found is None:
        return None
    user_id, handle, name, avatar_id = found
    return {"id": user_id, "handle": handle, "name": name, "avatar_id": avatar_id}


async def names_by_handles(
    session: AsyncSession, handles: Sequence[str]
) -> dict[str, str]:
    """Handle → the name the person or AI teammate is shown by, in one
    statement; see ``UserRepository.names_by_handles``."""
    return await UserRepository(session).names_by_handles(handles)


async def search_accounts(
    session: AsyncSession, q: str, limit: int
) -> Sequence[tuple[str, str]]:
    """(handle, 昵称) —— 按关键词找账号，给「加管理员」那个选择器用。

    Lives beside the other two rather than in the calling domain, for the reason
    ``chosen_avatars_by_handle`` states: what an account is called is a fact about
    `User`/`UserProfile`, and the two rules that are easy to get wrong — a missing
    profile must not hide the account, and agents are not candidates — are written
    once, in ``UserRepository.search_accounts``.
    """
    return await UserRepository(session).search_accounts(q, limit)


async def chosen_avatars_by_handle(
    session: AsyncSession, handles: Iterable[str]
) -> dict[str, int]:
    """handle -> 这个人**自己选过**的头像，没选过的不在里面。

    Two queries for a whole page (handles -> users, users -> profiles), never one
    per row: a list, its comments and its notes are all drawn at once, so a
    per-row lookup would be twenty round-trips for twenty faces.

    Lives beside ``user_by_handle`` rather than in the calling domain because
    "which avatar did this person pick" is a fact about `UserProfile`. A caller
    that copied this in would also have to copy the one rule that is easy to get
    wrong — a person who never picked one is **absent from the mapping**, not
    mapped to the global default, since every registration path hardcodes that
    default and returning it would hand twenty people the same face. The
    criterion itself is ``UserProfileRepository.chosen_avatar_ids``; it
    recognises the default row by ``avatar_type``, which is seed data and so
    differs per environment.
    """
    wanted = {h for h in handles if h}
    if not wanted:
        return {}
    users = await UserRepository(session).get_by_handles(sorted(wanted))
    chosen = await UserProfileRepository(session).chosen_avatar_ids(
        [u.id for u in users.values()]
    )
    return {
        handle: chosen[user.id] for handle, user in users.items() if user.id in chosen
    }


def is_valid_username(username: str) -> bool:
    """The one username rule every registration entry point applies."""
    return _USERNAME_RE.fullmatch(username) is not None


async def faces_by_handle(
    session: AsyncSession, handles: Iterable[str]
) -> dict[str, tuple[str | None, int | None]]:
    """handle -> (昵称, 自己挑过的头像 id)，平台上没有这个 handle 的不在里面。

    和 ``chosen_avatars_by_handle`` 走同一条实现路径 —— 一次把 handle 翻成 user，
    再一次把（昵称, 头像）一起取回来，**总共两条查询**，名单多长都是两条。分成
    「查昵称」「查头像」两次会让同一个 join 写两遍，而「哪一行是默认头像」这条规则
    也就多了一个漂开的机会（现状：`UserProfileRepository` 里只此一处）。

    和 ``chosen_avatars_by_handle`` 的唯一差别是**缺省怎么写**：那边「没挑过」就
    整条不见，调用方据此画彩色首字母；这边一行的名字和脸要一起画，所以**有账号的
    人一定在映射里**（没昵称、没挑过就是 (None, None)），只有平台上根本没有这个
    handle 时整条缺失 —— 部署配置里写错一个名字是允许的，那一行仍然是名单的一份。

    放在这里而不是调用方：和旁边两个一样，「这个账号叫什么、有没有挑过头像」是
    `User` / `UserProfile` 的事实，写一份才不会两边各答一次「删掉的账号算不算」。
    """
    wanted = {h for h in handles if h}
    if not wanted:
        return {}
    users = await UserRepository(session).get_by_handles(sorted(wanted))
    profiles = await UserProfileRepository(session).nickname_and_avatar_by_user_id(
        [u.id for u in users.values()]
    )
    return {
        handle: profiles.get(user.id, (None, None)) for handle, user in users.items()
    }


def normalize_nickname(raw: str) -> str:
    """Trim a user-supplied nickname and reject the unusable ones.

    Length beyond emptiness is not constrained on purpose: the only rules are
    non-empty, within the storage bound, and containing something readable.
    """
    nickname = raw.strip()
    if not nickname:
        raise UnprocessableEntityError("Nickname must not be empty")
    if len(nickname) > NICKNAME_MAX_LENGTH:
        raise UnprocessableEntityError(
            f"Nickname must be at most {NICKNAME_MAX_LENGTH} characters"
        )
    if not _NICKNAME_MEANINGFUL_RE.search(nickname):
        raise UnprocessableEntityError(
            "Nickname must contain at least one letter, digit or Chinese character"
        )
    return nickname


def user_service(session: AsyncSession) -> "UserService":
    """接在这个 session 上的 ``UserService`` —— 和 ``team.services.team_service``
    同一个用意：别的领域要用户资料就走这里，不必为了接线去 import
    ``user.repositories``（守卫见 ``tests/unit/test_domain_import_guard.py``）。
    """
    return UserService(UserProfileRepository(session))


def user_profile_service(session: AsyncSession) -> "UserProfileService":
    """接在这个 session 上的 ``UserProfileService`` —— 资料读改的路由走这里，
    不必为了接线自己构造 ``UserProfileRepository``（守卫见
    ``tests/unit/test_domain_import_guard.py``）。
    """
    return UserProfileService(UserProfileRepository(session))


class UserService:
    """Read-only operations for user profiles (used by other domains)."""

    def __init__(self, repo: UserProfileRepository) -> None:
        self._repo = repo

    async def get_users_by_ids(self, ids: Sequence[int]) -> dict[int, UserProfile]:
        return await self._repo.get_profiles_by_user_ids(ids)

    async def get_handles_by_ids(self, ids: Sequence[int]) -> dict[int, str]:
        return await self._repo.usernames_by_user_ids(ids)

    async def chosen_avatar_ids(self, ids: Sequence[int]) -> dict[int, int]:
        """user_id -> 这个人**自己挑过**的头像，没挑过的整条不在里面。

        A domain that draws a face (notifications, feedback) has to come through
        here instead of reading the profile's ``avatar_id``: every registration
        path writes the global default into that column, so using it directly
        hands everyone who never picked a face the same one. The criterion itself
        lives in ``UserProfileRepository.chosen_avatar_ids`` and is not repeated.
        """
        return await self._repo.chosen_avatar_ids(ids)


class AccountService:
    """账号表（`User`）上的读 —— 平台看板问「有多少账号、这七天来了几个」。

    **Why this one takes a session and its three neighbours take a repository:**
    它们三个的调用点只有用户自己的路由，而路由手里本来就已经握着那几个仓储（它们
    还要用它做别的事），把仓储传进来省一次构造。这一个开给的是**别的领域**，而那些
    领域不许 import `UserRepository` —— 建仓储这一步留在门里面，越界才不成立。所以
    它拿 session，和 `FeedbackService` / `AdminService` 同一个形状。

    它面对的是账号表而不是 profile：旁边三个类全是「资料」那一侧（昵称、头像、
    关注、实名），而账号的存量与新增问的是 `User` 自己的行。
    """

    def __init__(self, session: AsyncSession) -> None:
        self._repo = UserRepository(session)

    async def count_accounts(self) -> int:
        return await self._repo.count_accounts()

    async def count_accounts_by_kind(self) -> dict[str, int]:
        """真人 / agent 的存量拆分。判据是 `agent_bindings`（与
        `IdentityService.is_agent` 同一份），见
        `UserRepository.count_accounts_by_kind`。"""
        return await self._repo.count_accounts_by_kind()

    async def accounts_series(
        self, *, since: datetime, until: datetime
    ) -> dict[date, int]:
        """窗口内按 UTC 的天新增的账号数，稀疏；补 0 由调用方做。"""
        return await self._repo.accounts_series(since=since, until=until)

    async def accounts_series_by_kind(
        self, *, since: datetime, until: datetime
    ) -> dict[str, dict[date, int]]:
        """同 `accounts_series`，但真人 / agent 各一条。"""
        return await self._repo.accounts_series_by_kind(since=since, until=until)

    async def count_accounts_between(self, *, since: datetime, until: datetime) -> int:
        """窗口内新增的账号总数（`accounts_series` 的合计版，看板环比用）。"""
        return await self._repo.count_accounts_between(since=since, until=until)


class UserProfileService:
    """Profile update operations."""

    def __init__(self, profile_repo: UserProfileRepository) -> None:
        self._profile_repo = profile_repo

    async def update_profile(
        self,
        *,
        user_id: int,
        nickname: str | None = None,
        intro: str | None = None,
        avatar_id: int | None = None,
    ) -> None:
        if nickname is not None:
            nickname = normalize_nickname(nickname)
        profile = await self._profile_repo.get_profile_by_user_id(user_id)
        if profile is None:
            raise NotFoundError("User profile not found")
        # Every signed-in user reads a profile, so what changes in it is
        # published; what stays as it was has been through this already.
        await review_text(
            TextKind.NAME, [nickname if nickname != profile.nickname else None]
        )
        await review_text(
            TextKind.PUBLIC_TEXT, [intro if intro != profile.intro else None]
        )
        await self._profile_repo.update_profile(
            profile, nickname=nickname, intro=intro, avatar_id=avatar_id
        )


class UserAuthService:
    """Authentication-related user operations (login/refresh helpers)."""

    def __init__(
        self,
        user_repo: UserRepository,
        profile_repo: UserProfileRepository,
        stats_repo: UserStatistics,
    ) -> None:
        self._user_repo = user_repo
        self._profile_repo = profile_repo
        self._stats_repo = stats_repo

    async def authenticate(
        self,
        username: str,
        password: str,
    ) -> tuple[User, UserProfile] | None:
        """Validate username/password against the stored credential.

        Returns (user, profile) when successful; otherwise None.
        """
        user = await self._user_repo.get_by_username(username)
        if user is None or not await self.verify_password(user, password):
            return None

        profile = await self._profile_repo.get_profile_by_user_id(user.id)
        if profile is None:
            # In the Kotlin / NestJS world every active user should have a profile.
            # If it is missing, treat as authentication failure for now.
            return None

        return user, profile

    async def verify_password(self, user: User, password: str) -> bool:
        """Check ``password`` against the user's stored credential.

        An SRP record is checked by recomputing its verifier and, on a match,
        replaced with a bcrypt hash. A password bcrypt cannot hold (over 72
        bytes) is accepted but leaves the SRP record in place.
        """
        stored = user.hashed_password or ""
        if not stored or not password:
            return False
        if not stored.startswith("SRP:"):
            return await check_password(password, stored)
        if not srp_password_matches(stored, user.username, password):
            return False
        if not password_too_long(password):
            await self._user_repo.update_password(
                user.id, await hash_password(password)
            )
        return True

    async def get_user_with_profile(self, user_id: int) -> tuple[User, UserProfile]:
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise ValueError("User not found")
        profile = await self._profile_repo.get_profile_by_user_id(user_id)
        if profile is None:
            raise ValueError("User profile not found")
        return user, profile

    async def get_user_by_email(self, email: str) -> User | None:
        return await self._user_repo.get_by_email(email)

    async def get_user(self, user_id: int) -> User | None:
        """The account row itself, alive only (``deleted_at IS NULL``).

        The signed-in-caller routes read a couple of the caller's own columns
        off it (``email``, ``hashed_password``). Like this class's other reads
        it comes through ``UserRepository``, so a retired account reads as
        absent — the route may not reach for ``session.get(User, ...)`` itself
        (C2 in ``.importlinter``). ``get_user_with_profile`` is the same row
        together with the caller's profile; this one is the bare account.
        """
        return await self._user_repo.get_by_id(user_id)

    async def update_password(self, user_id: int, new_password: str) -> None:
        hashed = await hash_password(new_password)
        await self._user_repo.update_password(user_id, hashed)

    async def update_email(self, user: User, email: str) -> None:
        """把账号的邮箱换成 ``email``；这个地址已被别的活账号占着时抛
        ``IntegrityError``（``uq_user_email_lower``），会话仍可用。判据只有
        ``UserRepository.update_email`` 一处（``/users/me/email`` 走这道门）。
        """
        await self._user_repo.update_email(user, email)

    @staticmethod
    def _reject_reserved(username: str) -> None:
        """A handle the platform already uses to mean "not a person" (#345).

        Lives here rather than in the route because all three registration
        entry points converge on this service — and because 芝士's own rows go
        through the repository instead, which is exactly the bypass that must
        keep working (`IdentityService._create_agent_user` creates `cheese` and
        `cheese-<topic>`).
        """
        if is_reserved_username(username):
            raise ValueError("USERNAME_RESERVED")

    async def is_username_taken(self, username: str) -> bool:
        return await self._user_repo.is_username_taken(username)

    async def is_email_taken(self, email: str) -> bool:
        return await self._user_repo.is_email_taken(email)

    async def register_with_password(
        self,
        *,
        username: str,
        nickname: str,
        email: str,
        password: str,
        default_avatar_id: int = 1,
    ) -> tuple[User, UserProfile]:
        """Create a new user whose password is stored as a bcrypt hash.

        The email code is the caller's to check; this does not send mail.
        """
        self._reject_reserved(username)
        if await self._user_repo.is_username_taken(username):
            raise ValueError("USERNAME_TAKEN")
        if await self._user_repo.is_email_taken(email):
            raise ValueError("EMAIL_TAKEN")

        hashed = await hash_password(password)
        return await self._create_account(
            username=username,
            email=email,
            hashed_password=hashed,
            nickname=nickname,
            avatar_id=default_avatar_id,
        )

    async def register_oauth_decision(
        self,
        *,
        email: str,
        username: str,
        nickname: str,
        password: str | None = None,
        default_avatar_id: int = 1,
    ) -> tuple[User, UserProfile]:
        """Create the account chosen on the OAuth decision page. The user picked
        the username/nickname and optionally set a password; without one the
        account authenticates solely through the provider."""
        self._reject_reserved(username)
        hashed = await hash_password(password) if password else None
        return await self._create_account(
            username=username,
            email=email,
            hashed_password=hashed,
            nickname=nickname or username,
            avatar_id=default_avatar_id,
        )

    async def _create_account(
        self,
        *,
        username: str,
        email: str,
        hashed_password: str | None,
        nickname: str,
        avatar_id: int,
    ) -> tuple[User, UserProfile]:
        """Insert the user and its profile; the unique indexes decide.

        The callers' taken-checks only give an earlier answer: two requests can
        both pass them. The loser's insert fails on ``uq_user_username_lower``
        or ``uq_user_email_lower`` and gets the same errors the checks raise.
        """
        try:
            user = await self._user_repo.create_user(
                username=username,
                email=email,
                hashed_password=hashed_password,
            )
        except IntegrityError:
            if await self._user_repo.is_username_taken(username):
                raise ValueError("USERNAME_TAKEN") from None
            if await self._user_repo.is_email_taken(email):
                raise ValueError("EMAIL_TAKEN") from None
            raise
        profile = await self._profile_repo.create_profile(
            user_id=user.id,
            nickname=nickname,
            intro="",
            avatar_id=avatar_id,
        )
        return user, profile

    @staticmethod
    def _base_user_dto(
        user: User, profile: UserProfile, chosen_avatar_id: int | None
    ) -> dict:
        """``avatarId`` 给的是这个人**自己挑过**的那张，没挑过是 ``None``。

        不能回 ``profile.avatar_id``：每条注册路径都往那一列写死全局默认头像
        （``default_avatar_id: int = 1``），照原样回它会让所有没挑过头像的人共用
        同一张脸 —— 而区分人正是头像唯一的活。判据只有一处，调用方从
        ``UserProfileRepository.chosen_avatar_ids`` 拿到，这里只负责放进 dto。
        """
        return {
            "id": user.id,
            "username": user.username,
            "nickname": profile.nickname,
            "avatarId": chosen_avatar_id,
            "intro": profile.intro,
        }

    async def build_user_dto(
        self,
        user: User,
        profile: UserProfile,
        viewer_id: int | None = None,
    ) -> dict:
        """Map User + UserProfile into a UserDto-compatible dict with counts."""
        # 「自己」这条链（/users/me、登录、注册、passkey……）上的默认脸总源头就是
        # 这里：档案上的 avatar_id 含注册时写死的全局默认。问一次挑没挑过，
        # 没挑过的人拿到 None，前端据此画彩色首字母。
        chosen = await self._profile_repo.chosen_avatar_ids([user.id])
        base = self._base_user_dto(user, profile, chosen.get(user.id))
        stats = await self._stats_repo.aggregate(user.id)
        if viewer_id == user.id:
            # Only the owner is told: an account without an address of its own
            # must add one before it can be recovered.
            base["emailMissing"] = is_placeholder_email(user.email)
            # Filled in for them wherever a form asks how to reach them.
            base["email"] = None if base["emailMissing"] else user.email
            # Their own pick only: the page adopts it wherever they sign in.
            base["language"] = user.language
            # The page compares it with the browser's and reports a change.
            base["timezone"] = user.timezone
            # Whether the page still sends them to the new-user guide, and the
            # answers it shows again when they open it from the help menu.
            base["onboarded_at"] = (
                user.onboarded_at.isoformat() if user.onboarded_at else None
            )
            base["work_role"] = user.work_role
            base["organization"] = user.organization

        base.update(
            {
                "question_count": stats["questionCount"],
                "answer_count": stats["answerCount"],
                "team_count": stats["teamCount"],
                "task_participation_count": stats["taskParticipationCount"],
                "submission_count": stats["submissionCount"],
            }
        )
        return base
