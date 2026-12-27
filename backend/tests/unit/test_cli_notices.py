"""聊天区里那些不该以芝士的名义出现的英文。

两类，处理办法不同：CLI 自己印的换成中文故障卡（归属错了比语言错了更糟），
芝士自己写的通篇英文则落库但不露面（不翻译、不删，只是不占聊天区）。

用例里的每一句都是从真实会话记录里抓出来的原文，不是编的 —— 前两句在 200 个
会话里出现了 57 次。归属比语言更要紧：一个平台故障被读成 AI 的回答，谁也不知道
该找谁。
"""

import pytest

from app.domain.agent.cli_notices import cli_notice
from app.domain.agent.platform_failures import (
    CONTROL_PLANE_UNAVAILABLE_CODE,
    MODEL_LIMIT_REACHED_CODE,
    PROVIDER_OVERLOADED_CODE,
    PROVIDER_UNREACHABLE_CODE,
    RESPONSE_TRUNCATED_CODE,
    SUBSCRIPTION_ACCOUNTS_COOLING_CODE,
    SUBSCRIPTION_EGRESS_OFFLINE_CODE,
    classify_cli_notice,
)


def test_the_two_most_common_ones_are_recognised():
    assert (
        classify_cli_notice("API Error: Unable to connect to API (ConnectionRefused)")
        == PROVIDER_UNREACHABLE_CODE
    )
    assert (
        classify_cli_notice("API Error: Unable to connect to API (ECONNRESET)")
        == PROVIDER_UNREACHABLE_CODE
    )


def test_the_rest_of_the_real_ones():
    assert (
        classify_cli_notice(
            "API Error: 502 Bad Gateway. This is a server-side issue, usually "
            "temporary — try again in a moment."
        )
        == PROVIDER_OVERLOADED_CODE
    )
    assert (
        classify_cli_notice(
            "API Error: 529 Overloaded. This is a server-side issue, usually temporary."
        )
        == PROVIDER_OVERLOADED_CODE
    )
    assert (
        classify_cli_notice("You've reached your Fable limit. /model to switch models.")
        == MODEL_LIMIT_REACHED_CODE
    )
    assert (
        classify_cli_notice(
            "API Error: Response stalled mid-stream. The response above may "
            "be incomplete."
        )
        == RESPONSE_TRUNCATED_CODE
    )


def test_a_models_spent_upstream_cap_is_a_failed_model_call():
    """Our gateway's lifetime cap on an upstream key words itself like a rate
    limit (`deploy/gateway/spend_cap.py`). It is the platform's key: the room
    reads a failed model call with a retry that works once the cap is raised,
    and the operators are told it was the cap."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        _turn_failure_notice,
        platform_side_cause,
    )

    line = (
        "API Error: Server is temporarily limiting requests (not your usage limit)"
        " · gemini/gemini-4-argon has reached its spend cap: $1005.08 of $1000.00."
        " Received Model Group=gemini-4-argon\nAvailable Model Group Fallbacks=None"
        "（rate_limit）"
    )
    assert classify_cli_notice(line) == MODEL_LIMIT_REACHED_CODE
    said, meta = _turn_failure_notice(line, None)
    assert said == say("turnFailedModelError")
    assert meta["retryable"] is True
    assert platform_side_cause(line) == MODEL_LIMIT_REACHED_CODE


@pytest.mark.parametrize(
    "line",
    [
        # The admission check could not say which project this call is billed
        # to, and the platform has a Claude login to fall back on.
        "API Error: 503 cheese: task billing attribution is temporarily "
        "unavailable; retry shortly. This is a server-side issue, usually "
        "temporary — try again in a moment. If it persists, check "
        "https://status.claude.com.（server_error）",
        # The same 503 with no Claude login to fall back on: the control plane
        # could not place the request at all.
        "API Error: 503 cheese: the control plane could not say where this "
        "request goes, and the platform has no Claude login to fall back on; "
        "retry shortly",
    ],
)
def test_the_metering_proxys_admission_outage_is_the_platforms_to_fix(line):
    """The proxy's 503 when it cannot ask who the call is billed to is neither
    an overloaded provider nor a spent account. It used to reach the room as
    「平台的 AI 服务额度暂时不足」, because its own wording contains the word
    "billing". The room reads a failed model call with a retry, the service's
    words kept whole behind it; the operators are told it was the proxy, which
    an overloaded provider is not."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        _turn_failure_notice,
        platform_side_cause,
    )

    assert classify_cli_notice(line) == CONTROL_PLANE_UNAVAILABLE_CODE
    said, meta = _turn_failure_notice(line, None)
    assert said == say("turnFailedModelError")
    assert meta["retryable"] is True
    assert line in meta["detail"]
    assert platform_side_cause(line) == CONTROL_PLANE_UNAVAILABLE_CODE
    assert platform_side_cause("API Error: 502 Bad Gateway.") is None


def test_the_metering_proxys_offline_egress_is_the_platforms_to_fix():
    """The proxy's 503 for an egress that does not answer is not an overloaded
    provider: the machine has to come back, and the operators are told so."""
    from app.domain.agent.turn.state.notices import platform_side_cause

    line = (
        'API Error: 503 {"type":"error","error":{"type":"api_error","message":'
        '"cheese: the subscription egress is offline, so no model call was made. '
        'It works again once that machine is back online."}}'
    )
    assert classify_cli_notice(line) == SUBSCRIPTION_EGRESS_OFFLINE_CODE
    assert platform_side_cause(line) == SUBSCRIPTION_EGRESS_OFFLINE_CODE


# ---- 不能误伤芝士自己的话 ----


def test_a_chinese_message_quoting_the_error_is_still_a_message():
    # 芝士讨论这个报错时会把原话引进来。那条消息是它说的话，不能被换掉 ——
    # 这正是本话题里发生过的事。
    text = (
        "查到了：`API Error: Unable to connect to API (ConnectionRefused)` "
        "在本平台有两个完全不同的根因，别混为一谈。"
    )
    assert classify_cli_notice(text) is None
    assert cli_notice(text) is None


def test_a_long_english_message_is_content_not_a_notice():
    # 提示是短的。长成一段的东西是内容，哪怕它以同样的词开头。
    text = "API Error: Unable to connect to API (ConnectionRefused). " + "x" * 400
    assert classify_cli_notice(text) is None


def test_an_ordinary_english_sentence_is_left_alone():
    # 模型自己写的英文过场话不归这里管（那是另一半，靠提示词/小模型）。
    assert classify_cli_notice("I'll start by confirming the environment.") is None
    assert classify_cli_notice("Now the test pinning those two env vars:") is None


def test_it_must_start_with_the_known_opening():
    # 只在句中出现不算 —— 否则一句「the log says API Error: ...」也会被吞掉。
    assert classify_cli_notice("the log says API Error: 502 Bad Gateway") is None


# ---- 换成什么 ----


@pytest.mark.parametrize(
    "original",
    [
        "API Error: Unable to connect to API (ConnectionRefused)",
        "API Error: 529 Overloaded. This is a server-side issue.",
        "API Error: 502 Bad Gateway. This is a server-side issue, usually temporary.",
        "You've reached your Fable limit. /model to switch models.",
    ],
)
def test_a_failed_model_call_says_only_that_with_a_retry(original):
    """Whatever made calling the model fail, the room reads one line of the
    platform's own, offered with a retry. The CLI's English is the only copy
    of what the service said: folded behind it, not dropped."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import _turn_failure_notice

    line, meta = _turn_failure_notice(original, None)
    assert line == say("turnFailedModelError")
    assert meta["severity"] == "error"
    assert meta["retryable"] is True
    assert original in meta["detail"]


def test_a_cli_line_about_the_turn_itself_keeps_its_own_card():
    """What the CLI says about the reply itself, not about calling the model,
    is still its own card in the platform's words."""
    original = (
        "API Error: Response stalled mid-stream. The response above may be incomplete."
    )
    result = cli_notice(original)
    assert result is not None
    line, meta = result
    assert "API Error" not in line
    assert original in meta["detail"]


# ---- 同一句话结束了一轮 ----


def test_a_turn_ended_by_the_subscription_cooling_down_tells_the_operators():
    """FB-87: the proxy refused every call because each Claude account of the
    subscription was cooling down, and the room read only 「本轮未完成」. The
    room reads a failed model call with a retry, the service's words behind it;
    the subscription's accounts are the platform's, so its operators are told
    which cause it was."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        _turn_failure_notice,
        platform_side_cause,
    )

    said = (
        "API Error: Server is temporarily limiting requests (not your usage "
        "limit) · cheese: all Claude accounts are cooling down（rate_limit）"
    )
    line, meta = _turn_failure_notice(said, None)
    assert line == say("turnFailedModelError")
    assert said in meta["detail"]
    assert platform_side_cause(said) == SUBSCRIPTION_ACCOUNTS_COOLING_CODE


def test_a_turn_the_provider_throttled_says_so():
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import _turn_failure_notice

    line, _ = _turn_failure_notice(
        "API Error: Server is temporarily limiting requests (not your usage limit)",
        None,
    )
    assert line != say("turnFailedService")


@pytest.mark.parametrize(
    "said",
    [
        # The shape of the refusal that ended a conversation for good: an image
        # in it that does not decode, refused through the model gateway.
        "API Error: 400 litellm.BadRequestError: DeepseekException - "
        '{"error":{"message":"messages.138.content.0.tool_result.image[0]: You '
        'have uploaded an unsupported image.","type":"invalid_request_error"}}',
        'API Error: 400 {"type":"error","error":{"type":"invalid_request_error",'
        '"message":"Could not process image"}}',
    ],
)
def test_a_request_refused_as_invalid_is_not_offered_again(said):
    """The model's API refused the request as invalid. A retry sends the same
    conversation and is refused the same way, so the card does not offer one —
    whichever provider refused it — and the service's words stay behind it."""
    from app.domain.agent.turn.state.notices import _turn_failure_notice

    _, meta = _turn_failure_notice(said, None)
    assert not meta.get("retryable")
    assert said in meta["detail"]


def test_a_spent_member_quota_is_told_as_a_quota_and_offers_a_retry():
    """The provider refuses the call with status 400 because the platform's
    monthly allowance in its organisation there is spent. Nothing in the
    conversation is wrong, so the card must not say the request was invalid,
    and a retry is offered: it goes through once another route serves the
    model or the allowance is back. Seen on dev."""
    from app.domain.agent.resumable_failures import classify
    from app.domain.agent.turn.state.notices import _turn_failure_notice

    said = (
        "API Error: 400 litellm.BadRequestError: AnthropicException - "
        '{"error":"本月成员额度已用完，无法继续使用组织付费资源，'
        '请申请临时额度或调整成员额度后重试。"}'
    )
    line, meta = _turn_failure_notice(said, None)
    assert meta.get("code") == "member_quota_exhausted"
    assert meta.get("retryable") is True
    assert "额度" in str(line)
    assert "无效请求" not in meta["detail"]
    assert said in meta["detail"]
    # No wait the platform could name refills it, so the platform does not
    # start it again by itself; the retry is the person's.
    assert classify(said) is None


def test_a_spent_member_quota_on_the_projects_own_connection_is_the_teams():
    """The same refusal from a provider the project's people connected
    themselves: the allowance is the team's, so the card names their
    connection and their administrator there, keeps the retry and the way to
    the settings, and does not say the platform's administrators were told
    (they were not: the platform does not carry an own connection)."""
    from app.domain.agent.turn.state.notices import (
        OWN_OUT_OF_CREDIT_CODE,
        _turn_failure_notice,
        platform_side_cause,
    )

    said = (
        "API Error: 400 litellm.BadRequestError: AnthropicException - "
        '{"error":"本月成员额度已用完，无法继续使用组织付费资源，'
        '请申请临时额度或调整成员额度后重试。"}'
    )
    line, meta = _turn_failure_notice(said, None, own=True, service="Moark")
    assert "Moark" in str(line)
    assert "平台" not in str(line) and "平台" not in str(meta.get("detail"))
    assert meta.get("code") == OWN_OUT_OF_CREDIT_CODE
    assert meta.get("retryable") is True
    assert said in meta["detail"]
    assert platform_side_cause(said, own=True) is None


def test_a_failure_the_platform_cannot_place_still_offers_a_retry():
    from app.domain.agent.turn.state.notices import _turn_failure_notice

    _, meta = _turn_failure_notice("upstream connect error before headers", None)
    assert meta.get("retryable") is True


# ---- 一场对话大到装不下，整理又失败 ----


REFUSED_BY_A_FULL_CONVERSATION = (
    "Prompt is too long · automatic compaction failed: Failed to authenticate."
    " API Error: 401 Authentication Error, litellm.PermissionDeniedError:"
    " Model is blocked（invalid_request）"
)


def test_a_conversation_too_long_to_compact_is_recognised_as_its_own_failure():
    from app.domain.agent.platform_failures import is_compaction_refused

    assert is_compaction_refused(REFUSED_BY_A_FULL_CONVERSATION)
    # `Prompt is too long` alone is NOT it: the build says that for an input
    # too long for another reason, and for a turn stopped mid-compaction —
    # both states a retry gets past (the build's own release notes).
    assert not is_compaction_refused("Prompt is too long: 210000 tokens > 200000")
    # Nor is an ordinary failed model call.
    assert not is_compaction_refused("API Error: 429 rate limited")
    assert not is_compaction_refused("")
    # Nor a failure whose text merely mentions it: the line is matched from its
    # start, like every other one this module reads. Matching it anywhere would
    # take this conversation's retry and its resume away for a log's sake.
    assert not is_compaction_refused(
        "Some other failure; the log says automatic compaction failed earlier"
    )


def test_a_conversation_too_long_to_compact_offers_no_retry_and_says_why():
    """The one failure whose right advice is not 「再试一次」: every retry sends
    the same over-long conversation to be refused the same way. The room is told
    what is true, the files are safe, and the service's words stay behind the
    detail."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        CONTEXT_FULL_CODE,
        _turn_failure_notice,
    )

    line, meta = _turn_failure_notice(REFUSED_BY_A_FULL_CONVERSATION, None)
    assert line == say("turnFailedContextFull")
    assert meta["code"] == CONTEXT_FULL_CODE
    # Not the failed-model-call card: that one offers a retry, and `notice`
    # writes the key only when it is true.
    assert "retryable" not in meta
    assert say("turnFailedContextFullHint") in meta["detail"]
    assert REFUSED_BY_A_FULL_CONVERSATION in meta["detail"]


def test_on_the_projects_own_connection_the_room_is_not_told_admins_were_alerted():
    """`platform_side_cause(own=True)` is None: the platform sends no alert for a
    call it does not carry. A hint claiming 「已经报给平台管理员」 there would be
    a sentence nobody acted on, so the own route gets its own."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        _turn_failure_notice,
        platform_side_cause,
    )

    line, meta = _turn_failure_notice(REFUSED_BY_A_FULL_CONVERSATION, None, own=True)
    assert say("turnFailedContextFullOwnHint") in meta["detail"]
    assert say("turnFailedContextFullHint") not in meta["detail"]
    # And nothing goes to the platform's operators about it.
    assert platform_side_cause(REFUSED_BY_A_FULL_CONVERSATION, own=True) is None
    assert platform_side_cause(REFUSED_BY_A_FULL_CONVERSATION) is not None


def test_the_platform_does_not_start_that_turn_again_by_itself():
    """A turn the platform re-sends on a timer retries a conversation that does
    not fit, for as long as the streak allows — the 「永远点不通的重试」 this
    exists to stop (`resumable_failures.classify`)."""
    from app.domain.agent.resumable_failures import classify

    assert classify(REFUSED_BY_A_FULL_CONVERSATION) is None


def test_a_conversation_refused_for_size_at_the_api_is_the_same_failure():
    """The other half of the same state: the request is refused for size before
    any compaction can help. It used to reach a room as 「可能有解不开的图片」,
    which sent people hunting an image that was not the problem."""
    from app.core.sentences import say
    from app.domain.agent.turn.state.notices import (
        CONTEXT_FULL_CODE,
        _turn_failure_notice,
    )

    said = (
        "API Error: 400 litellm.ContextWindowExceededError: "
        "litellm.BadRequestError: ContextWindowExceededError: DeepseekException - "
        '{"error":{"message":"This model\'s maximum context length is 1048576 '
        'tokens. However, you requested 1129046 tokens",'
        '"type":"invalid_request_error"}}'
    )
    line, meta = _turn_failure_notice(said, None)
    assert line == say("turnFailedContextFull")
    assert meta["code"] == CONTEXT_FULL_CODE


@pytest.mark.parametrize(
    "said",
    [
        # An ordinary invalid request — the image case this must NOT swallow.
        'API Error: 400 {"type":"error","error":{"type":"invalid_request_error",'
        '"message":"messages.3.content.0.image: unsupported image"}}',
        # A 500 is not a size problem.
        "API Error: 500 Internal Server Error",
        # A rate limit is not a size problem.
        "API Error: 429 rate limited",
    ],
)
def test_other_400s_are_not_read_as_a_conversation_too_long(said):
    from app.domain.agent.platform_failures import is_compaction_refused

    assert not is_compaction_refused(said)


def test_an_expired_login_is_its_own_failure_and_offers_no_retry():
    from app.domain.agent.platform_failure_cli_notices import is_login_expired
    from app.domain.agent.turn.state.notices import (
        LOGIN_EXPIRED_CODE,
        _turn_failure_notice,
    )

    said = (
        "Failed to authenticate: OAuth session expired and could not be "
        "refreshed (authentication_failed)"
    )
    assert is_login_expired(said)
    line, meta = _turn_failure_notice(said, None)
    assert meta["code"] == LOGIN_EXPIRED_CODE
    assert "retryable" not in meta
    assert meta["detail"] == said
    assert line.key == "turnFailedLoginExpired"


def test_a_failed_compaction_that_also_says_failed_to_authenticate_stays_a_compaction():
    from app.domain.agent.turn.state.notices import (
        CONTEXT_FULL_CODE,
        _turn_failure_notice,
    )

    said = "Prompt is too long · automatic compaction failed: Failed to authenticate"
    _, meta = _turn_failure_notice(said, None)
    assert meta["code"] == CONTEXT_FULL_CODE


def test_other_failures_that_mention_authenticating_are_not_an_expired_login():
    from app.domain.agent.platform_failure_cli_notices import is_login_expired

    assert not is_login_expired("")
    assert not is_login_expired(None)
    assert not is_login_expired("Could not Failed to authenticate the webhook")
    assert not is_login_expired("API Error: 503 service unavailable")
