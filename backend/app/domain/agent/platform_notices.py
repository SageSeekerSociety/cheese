"""平台在房间里说话的统一契约 —— 一行 `content` + 结构化 `meta`.

## 为什么有这个模块

平台自己在房间里说话曾经有两条路。一条是 `ChatService.post_system_event()`，落
`kind=event, author_type=platform`，前端渲染成居中灰字一行。另一条是
`runner.submit(author="system")`，它落下的其实是
`kind=message, author_type=human, author="system"` —— 一条**伪装成人**的聊天
消息，前端按真人发言渲染：完整气泡、头像、名字显示成 "system"。最长的一条（CI
失败播报）可以往房间里铺 4000 字符。

统一之后，平台说的每一句都是系统事件：`content` 是一行 ≤40 字的人话，自带「出了
什么事」；原话/日志尾巴/traceback 一律收进 `meta.detail`，由前端折叠展示。

## 信息不能丢，只能收起来

这是产品定的硬约束。所以 `detail` 永远是**原文的完整副本**（各调用点原有的截断
上限保持不变），不是摘要，也不能替换成一个「去别处看」的链接 —— 轮次失败的「服务
原话」根本没有第二个副本。

## 后端只发码，文案由前端渲染

`who` 回答的是「谁在管这件事」，它是三个码而不是三句话：`platform`（平台会自己
重试/自愈）、`cheese`（芝士接着处理）、`human`（要人来）。渲染成什么词是前端的
事。这跟 `platform_failures.py` 里已有的 code + copy contract 是同一条规矩 ——
后端拼死文案，前端就再也改不动它。

码本身、以及拼这份 `meta` 的 `notice()`，住在第 1 层的
`app/domain/notice_meta.py`：要用这套码的模块遍布每一层，它们不该为了几个字符串
向上够到第 5 层。这里只留要说给人听的那几句。

契约本身（字段名、码的语义）是前后端两张卡共用的，改它要回到父话题改，不能单方面
动。
"""

from __future__ import annotations

from app.core.sentences import say
from app.domain.notice_meta import (
    EVENT_DELIVERY_CHECKING,
    EVENT_DELIVERY_FALLBACK,
    EVENT_MEMORY_CHANGED,
    EVENT_TOOLS_RECOVERED,
    EVENT_TURN_QUEUED,
    SEVERITY_INFO,
    SEVERITY_WARN,
    WHO_PLATFORM,
    notice,
)


def tools_recovered_notice() -> tuple[str, dict]:
    """工具断了是平台的事，平台自己接回来并重发；房间里的人不用动手。"""
    return say("toolsRecovered"), notice(
        EVENT_TOOLS_RECOVERED,
        severity=SEVERITY_WARN,
        who=WHO_PLATFORM,
        detail=say("toolsRecoveredDetail"),
        detail_label=say("labelNote"),
    )


def catching_up_notice() -> tuple[str, dict]:
    """等的是这段对话自己的记录接回来，平台自己会往前推，没人需要动手。"""
    return say("catchingUp"), notice(
        EVENT_TURN_QUEUED,
        severity=SEVERITY_INFO,
        who=WHO_PLATFORM,
        detail=say("catchingUpDetail"),
        detail_label=say("labelWhatHappensNext"),
    )


def delivery_checking_notice() -> tuple[str, dict]:
    """A message whose write into the running session is still being
    checked: it went in once, and will not be sent twice."""
    return (
        say("deliveryChecking"),
        notice(EVENT_DELIVERY_CHECKING, severity=SEVERITY_INFO, who=WHO_PLATFORM),
    )


def delivery_fallback_notice() -> tuple[str, dict]:
    """A message that could not enter the running session went to the queue:
    the platform handles it from there."""
    return (
        say("deliveryFallback"),
        notice(
            EVENT_DELIVERY_FALLBACK,
            severity=SEVERITY_WARN,
            who=WHO_PLATFORM,
            detail=say("deliveryFallbackDetail"),
            detail_label=say("labelNote"),
        ),
    )


#: 运行记录里一次记忆改动的 diff 最多带多少行；多出来的说一句还有几行。
MEMORY_DIFF_LINES = 200

#: 一次记忆改动的三种说法：新建、改写、删掉。
_MEMORY_SAID = {
    "created": "memoryNoteCreated",
    "updated": "memoryNoteUpdated",
    "deleted": "memoryNoteDeleted",
}


def memory_changed_notice(
    *, op: str, private: bool, name: str, diff: str
) -> tuple[str, dict]:
    """agent 用 `cheese_memory` 改了一条记忆：一行说改了哪一条，diff 收进
    `detail`。``op`` 是 created / updated / deleted；``private`` 是这一条在一个人
    的私人记忆里（说成「你的私人」：这条记录只落在本人的私聊里）。"""
    lines = diff.splitlines(keepends=True)
    if len(lines) > MEMORY_DIFF_LINES:
        rest = len(lines) - MEMORY_DIFF_LINES
        diff = "".join(lines[:MEMORY_DIFF_LINES]) + f"... (+{rest})\n"
    where = say("memoryScopePrivate") if private else say("memoryScopeTeam")
    return say(_MEMORY_SAID[op], where=where, name=name), notice(
        EVENT_MEMORY_CHANGED,
        severity=SEVERITY_INFO,
        who=WHO_PLATFORM,
        detail=diff or None,
        detail_label=say("labelChanges"),
    )
