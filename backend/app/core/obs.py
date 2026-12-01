"""Observability (可观测性军规): 事事有日志、可查询、可关联.

- structlog renders every line as timestamped key=value (grep-able now,
  JSON-flippable later for aggregation).
- contextvars carry correlation ids: an HTTP request binds request_id, an agent
  turn binds turn/topic/project — every log line inside that async context
  carries them automatically (async-safe; no id threading through call args).
- stdlib logging (uvicorn, libraries) passes through the same formatter, so one
  stream holds everything, uniformly timestamped.
"""

import asyncio
import logging
import re
import time
import traceback
from pathlib import Path
from typing import Any

import structlog

from app.core import alerting

# Credential-bearing key names. `token` is the one that actually leaked: browsers
# cannot set an Authorization header on a WebSocket, so every WS carries
# `?token=<jwt>` — and uvicorn's access log prints the full URL, which put live
# session tokens in plaintext in `docker logs`. Anyone who could read the logs
# could impersonate the user.
#
# These match as the TAIL of an identifier (`anthropic_auth_token`, `db_password`)
# because that is how they appear in a repr. `code` is the exception: it is here
# only for the OAuth device flow's `?code=`, and matching it as a tail would
# scrub `status_code=500` out of every traceback that has one.
_SECRET_KEY_TAILS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "credential",
)
_SECRET_KEY = r"(?:[A-Za-z0-9]+_)*(?:" + "|".join(_SECRET_KEY_TAILS) + r")"
# `code` is only a credential in the OAuth device flow, where it arrives in a
# query string. As a bare `key=value` it matched everything else named code as
# well, and the damage was not limited to redacting a readable value:
#
# - an error code was replaced by `***` in the one place it mattered, so the
#   alert channel carried `{"code":***,"message":"Error: device offline"}` when
#   the status was the point (2026-09-16)
# - a log FORMAT STRING is scrubbed before logging formats it, so
#   `"... code=%s ..."` became `"... code=*** ..."` — one placeholder fewer than
#   arguments — and the logging call raised TypeError back into whatever was
#   being logged. Found by a line that logged a WebSocket close code, which took
#   three connector tests down with it.
#
# Anchored to `?`/`&` it still covers the flow it was added for and nothing else.
_OAUTH_CODE_RE = re.compile(r"([?&]code=)[^\s&#]+", re.IGNORECASE)
# Where a key or a credential can start: a word boundary, or right after an
# escape sequence written out as text. In `printf 'a=1\npassword=x'` and in
# JSON-escaped output the `n` of `\n` is a word character glued to the next
# word, so `\b` alone never sees `password` start there. Spelled "not after a
# word character, unless that character ends `\n`/`\t`/`\r`" rather than
# `(?:(?<=\\[ntr])|\b)`: every pattern below starts with a word character, so
# the two mean the same, and one assertion costs less than the alternation at
# every position of a megabyte of text. The letters are matched case-sensitively
# (`\N` is no escape) even in the patterns compiled with IGNORECASE.
_START = r"(?<!\w(?<!\\(?-i:[ntr])))"
# A quote, plain or escaped any number of times (`"`, `\"`, `\\\"`): JSON
# inside a string, or a string inside a shell command, escapes its quotes.
_QUOTE = r"(?:\\*[\"'])"
# Full-width and CJK punctuation (，。；：、！？（）「」【】“”…— and the rest of
# the CJK Symbols and Punctuation and Fullwidth Forms punctuation): Chinese text
# puts these right after a value with no space, and no credential contains one,
# so a value ends there. Without it `TOKEN=abc；第 2 到` lost the `；第` with the
# value. Full-width letters and digits are not in the ranges.
_FULLWIDTH_PUNCT = (
    "\u2010-\u2027\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
)
# `key=value`, `key: value`, and the QUOTED forms a repr produces: `token='x'`,
# `{"token": "x"}`, `{\"token\": \"x\"}`. The original pattern excluded quotes
# from the value, which meant it matched the query-string form and nothing else —
# a repr put the quote right where the value should start, so it matched zero
# characters and gave up.
#
# A value also ends at a written-out escape — `\n`, `\t`, `\r` (lowercase, after
# an odd number of backslashes) or an escaped quote at any depth. Without that,
# `TOKEN=a\npassword="b"` read as one value up to the `"`, and the password
# after it went out in the clear. Any other backslash stays part of the value:
# one before another character (`ab\cd`, `\N`), and an even run before `n`,
# `t` or `r` (`p\\nq` is a backslash, then `nq`). A value that itself holds a
# single backslash before a lowercase n, t or r (`C:\new`) ends there; that is
# the price of ending at a written-out newline.
_SECRET_KV_RE = re.compile(
    # The trailing `\3?` eats the value's own closing quote so the replacement
    # can put one back — otherwise a repr comes out as `token='***''`.
    _START
    + r"("
    + _SECRET_KEY
    + r")("
    + _QUOTE
    + r"?\s*[=:]\s*)("
    + _QUOTE
    + r"?)(?:[^\"'\s,;&}\])>\\"
    + _FULLWIDTH_PUNCT
    + r"]|(?:\\\\)+(?=(?-i:[ntr]))|\\+(?![\\\"']|(?-i:[ntr])))+\3?",
    re.IGNORECASE,
)
# `postgresql://user:pw@host` — the shape a DSN takes in the traceback of a
# database that would not connect, which is exactly when you read one.
_URL_CRED_RE = re.compile(r"(://[^\s:/@]+:)[^\s@/]+(@)")
# `Bearer <token>` carries no key name at all, so no key list can reach it.
_AUTH_SCHEME_RE = re.compile(
    _START + r"(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{4,}", re.IGNORECASE
)
# Last line: match the VALUE's shape, no key name involved. This is the only rule
# that survives a field name nobody predicted — and in a traceback the field
# names are unpredictable by construction (locals, reprs, third-party kwargs).
_SECRET_VALUE_RE = re.compile(
    _START + r"(?:"
    r"sk-[A-Za-z0-9_-]{8,}"  # Anthropic / OpenAI style
    r"|gh[pousr]_[A-Za-z0-9]{8,}"  # GitHub PAT / OAuth / server / refresh
    r"|github_pat_[A-Za-z0-9_]{8,}"
    r"|xox[abprs]-[A-Za-z0-9-]{8,}"  # Slack
    r"|AKIA[0-9A-Z]{12,}"  # AWS access key id
    r"|eyJ[A-Za-z0-9_-]{6,}(?:\.[A-Za-z0-9_-]+){2}"  # JWT
    r")"
)


def scrub_secrets(value: Any) -> Any:
    """Strip credentials out of a string, whatever shape they arrive in.

    Public because the log stream is no longer the only place credentials can
    surface: `domain.backend_log` pushes tracebacks into a room, where everyone
    can read them — and unlike `docker logs`, that audience does NOT already
    hold the keys. Same filter, so a shape only has to be recognized once.

    Four passes, because one pattern cannot see all four shapes. `Bearer` runs
    before the key/value pass so the latter cannot eat the scheme word and leave
    the credential behind it exposed.
    """
    if not isinstance(value, str):
        return value
    out = _AUTH_SCHEME_RE.sub(r"\1\2***", value)
    out = _SECRET_KV_RE.sub(r"\1\2\3***\3", out)
    out = _OAUTH_CODE_RE.sub(r"\1***", out)
    out = _URL_CRED_RE.sub(r"\1***\2", out)
    return _SECRET_VALUE_RE.sub("***", out)


class RedactSecrets(logging.Filter):
    """Strip credentials out of every log record, whoever emitted it.

    Applied to the root handler rather than to our own call sites: the leak came
    from uvicorn's access logger, i.e. code we do not call. Anything that reaches
    a handler goes through here.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub_secrets(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: scrub_secrets(v) for k, v in record.args.items()}
            else:
                record.args = tuple(scrub_secrets(a) for a in record.args)
        return True


class QuietRoutineAccess(logging.Filter):
    """Drop the access lines for calls that went through and nobody reads.

    The device connection is called by the backend tens of times a second on
    ``/internal/``, and probed on its health route; those lines were most of
    the journal, and it was keeping hours where it should keep weeks. A call
    that failed is still logged, and every other route is untouched.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn.access: (client, method, path, http version, status).
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        path, status = str(args[2]), args[4]
        routine = path.startswith("/internal/") or path in (
            "/healthz",
            "/readyz",
            "/health",
        )
        return not (routine and isinstance(status, int) and status < 400)


_ANSWERED_LIMIT = 200


def _what_the_server_answered(exc: BaseException | None) -> list[str]:
    """The status and body behind an HTTP error, which its own message omits.

    `httpx.HTTPStatusError` renders as `Client error '409 Conflict' for url
    '...'` — the status, and nothing the server actually said. The reason is in
    the body. On 2026-09-16 fifty of these were the device connection owner
    answering `device offline`; neither the alert nor the log line carried that
    word, so an error that named its own cause read as an unexplained one, and
    finding out took reading the owner's logs and asking it directly.

    Duck-typed on `.response` rather than importing httpx: this module sits
    below the HTTP client, and any client whose error carries a response gets
    the same treatment. The body is scrubbed — a 401 or a redirect can answer
    with the credential it rejected, and an alert reaches a chat group.
    """
    response = getattr(exc, "response", None)
    if response is None:
        return []
    lines = []
    status = getattr(response, "status_code", None)
    if status is not None:
        lines.append(f"状态：{status}")
    try:
        body = response.text
    except Exception:  # a body that will not read is not the news
        return lines
    if not isinstance(body, str) or not body.strip():
        return lines
    # One line: an alert is a list of short lines, and a JSON body arrives with
    # newlines in it.
    body = " ".join(body.split())
    if len(body) > _ANSWERED_LIMIT:
        body = body[:_ANSWERED_LIMIT] + "…"
    lines.append(f"对方回答：{scrub_secrets(body)}")
    return lines


_DETAIL_LIMIT = 200
# What structlog puts in the event dict that is not news: the message itself is
# the title, and the rest is rendering machinery.
_NOT_DETAIL = {
    "event",
    "timestamp",
    "level",
    "logger",
    # structlog renders the traceback into the event dict under this name. It is
    # reported below as the exception it is, one line of it, rather than pasted
    # into a chat message whole.
    "exception",
    "exc_info",
    "stack_info",
    "stack",
    "positional_args",
    "_record",
    "_from_structlog",
}
# An id in a message makes every occurrence unique, which is exactly what a
# repeat check must not think. Two rooms hitting one broken thing is one broken
# thing; which rooms is in the alert's body, not in what counts as "the same".
_AN_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b[0-9a-f]{12,}\b",
    re.IGNORECASE,
)
# What else varies between occurrences of one problem and so must not decide
# whether it has been reported: a count, a duration, a port, an object's address.
# "unable to reach the network for 3 ticks in a row" and "… for 34 ticks" are the
# same outage, and keyed on the text they were 32 alerts in one afternoon
# (2026-10-15), one per tick; an asyncpg connection's `at 0x7f…` made each
# "Exception closing connection" a problem of its own. Only the key is
# normalised; the alert still carries the text as logged.
_A_VARYING_NUMBER_RE = re.compile(r"0x[0-9a-f]+|\d+", re.IGNORECASE)


def _same_problem(text: str) -> str:
    return _A_VARYING_NUMBER_RE.sub("N", _AN_ID_RE.sub("<id>", text))


# Written onto an exception once it has been reported. One unhandled exception
# is logged three times on the way out — the request middleware, the catch-all
# handler, and uvicorn re-raising past both — and three alerts for one failure
# is how a channel teaches people that its counts mean nothing.
#
# The mark rides on the exception rather than in a table here because that is
# the thing whose identity decides it, and it then needs no eviction policy and
# cannot mistake a reused address for a repeat. A table of weak references would
# say the same and cannot be used: built-in exceptions refuse weak references.
_REPORTED = "_cheese_alerted"


def _first_report_of(exc: BaseException) -> bool:
    """False when this very exception has already been reported.

    An exception that will not take the mark is reported anyway: a duplicate
    alert is a nuisance, and a swallowed one is the thing this module exists to
    prevent.
    """
    if getattr(exc, _REPORTED, False):
        return False
    try:
        setattr(exc, _REPORTED, True)
    except (AttributeError, TypeError):
        pass
    return True


def _short(value: object) -> str:
    """One line, short enough to read in a chat message, with no credentials."""
    text = " ".join(scrub_secrets(str(value)).split())
    return text if len(text) <= _DETAIL_LIMIT else text[:_DETAIL_LIMIT] + "…"


def _where_it_was_raised(exc: BaseException) -> list[str]:
    """The line that actually raised, which no other field carries.

    An alert saying `异常：RuntimeError` and nothing else is a message whose
    entire content is that something went wrong — the reader still has to open
    the logs, and by then the container may have been redeployed out from under
    them. The deepest frame is the one line that tells them where to look.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return []
    last = frames[-1]
    where = f"抛出：{Path(last.filename).name}:{last.lineno} in {last.name}"
    return [where, f"　　{last.line}"] if last.line else [where]


# uvicorn's own words when a release outlasts --timeout-graceful-shutdown: it
# logs "Cancel N running task(s), timeout graceful shutdown exceeded" and then
# one "Exception in ASGI application" per request it cancelled, the
# CancelledError carrying this text. Both at ERROR, both on every release that
# catches a request still working (a work lease that waits on a machine runs
# for a minute and more), so the channel got a page per deploy for the one
# thing a deploy is supposed to do. The requests themselves are not lost from
# view: ResponseIntegrityAudit logs each one it saw cut, with its path.
_SHUTDOWN_CUT = "timeout graceful shutdown exceeded"


def _cut_by_release(record: logging.LogRecord) -> bool:
    """Whether this is uvicorn reporting the requests a shutdown cut short.

    Only uvicorn's records, and only its shutdown text: a CancelledError from
    anywhere else, or any other exception uvicorn reports, is still an alert.
    """
    if not record.name.startswith("uvicorn"):
        return False
    exc = record.exc_info[1] if record.exc_info else None
    if exc is not None:
        return isinstance(exc, asyncio.CancelledError) and _SHUTDOWN_CUT in str(exc)
    try:
        return _SHUTDOWN_CUT in record.getMessage()
    except Exception:  # a bad format string is not our bug
        return False


class AlertOnError(logging.Handler):
    """Put what the backend logs as an error where a person will actually see it.

    An error a browser shows is one way this platform fails. The other is
    background work failing where nobody is looking, and that is the one that
    went unnoticed: on 2026-09-16 the database refused 83 connections inside a
    single minute, and exactly ONE of them reached the request error handler.
    The rest were a harness poller, a hook-subscription recovery and two journal
    reads — each logged an exception and carried on, and the incident was found
    hours later by reading the logs. So this listens at the one place all of
    them already spoke: the root logger.

    `alerting.send` is fire-and-forget and carries its own budget (ten in five
    minutes, and it says so in the last one it sends), which is what keeps a
    storm of errors from becoming a storm of messages. With no webhook
    configured — every developer machine, every test — it is a no-op.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    @staticmethod
    def _summary(record: logging.LogRecord) -> tuple[str, list[str], str]:
        """Title, body, and what makes two of these the same problem.

        Everything the record carries goes in, not a list of field names chosen
        in advance: the fields that matter are bound by whoever logged, this
        handler cannot know them, and a whitelist silently drops the one that
        would have explained it. The 2026-09-17 alerts are the demonstration —
        a whitelist of five keys sent `异常：RuntimeError` with neither the
        message the device had written nor the request it belonged to, and the
        room, the correlation id and the raising line were all present and all
        discarded.
        """
        # structlog hands the formatter a dict; uvicorn and friends hand it a
        # string. Both reach this handler, so both shapes are read here.
        event = record.msg
        context: dict = {}
        if isinstance(event, dict):
            context = event
            title = str(event.get("event", ""))
        else:
            try:
                title = record.getMessage()
            except Exception:  # a bad format string is not our bug
                title = str(event)
        title = title or record.name
        lines = [
            f"来源：{record.name}",
            f"位置：{Path(record.pathname).name}:{record.lineno}",
        ]
        for key, value in context.items():
            if key in _NOT_DETAIL or value in (None, "", (), [], {}):
                continue
            lines.append(f"{key}：{_short(value)}")
        exc = record.exc_info[1] if record.exc_info else None
        kind = ""
        if exc is not None:
            kind = type(exc).__name__
            said = _short(exc)
            lines.append(f"异常：{kind}: {said}" if said else f"异常：{kind}")
            lines.extend(_what_the_server_answered(exc))
            lines.extend(_where_it_was_raised(exc))
        elif record.exc_info and record.exc_info[0] is not None:
            kind = record.exc_info[0].__name__
            lines.append(f"异常：{kind}")
        elif isinstance(context.get("exception"), str):
            # A rendered traceback and no exception object with it. Its last
            # line is the exception; the rest is the frames, which a chat
            # message is the wrong place for.
            rendered = [
                line for line in context["exception"].splitlines() if line.strip()
            ]
            if rendered:
                lines.append(f"异常：{_short(rendered[-1])}")
        key = "|".join(
            [
                record.name,
                _same_problem(title),
                kind,
                _same_problem(str(context.get("path", ""))),
            ]
        )
        return title, lines, key

    def emit(self, record: logging.LogRecord) -> None:
        # The alerter logs its own failures; forwarding those would be a loop.
        if record.name.startswith("app.core.alerting"):
            return
        try:
            if _cut_by_release(record):
                return
            exc = record.exc_info[1] if record.exc_info else None
            if exc is not None and not _first_report_of(exc):
                return
            title, lines, key = self._summary(record)
            alerting.send(f"后端报错：{title}", lines, key=key, when=record.created)
        except Exception:  # logging must never raise into a caller
            pass


def configure_logging() -> None:
    """Idempotent process-wide logging setup. Call before the app starts."""
    timestamper = structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False)
    pre_chain = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        timestamper,
    ]

    structlog.configure(
        processors=[
            *pre_chain,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # stdlib records (uvicorn etc.) get the same rendering + timestamps.
        foreign_pre_chain=pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            # A plain traceback, chosen explicitly. ConsoleRenderer's default is
            # whatever it can find: with rich importable it renders through rich
            # with show_locals=True, and every frame's locals get pretty-printed
            # into the stream. A FastAPI handler's locals hold the resolved
            # Dependant tree, so ONE unhandled exception becomes tens of
            # thousands of lines, rendered and written synchronously on the event
            # loop. That is not slow logging, it is an outage: on 2026-08-20 the
            # dev box served nothing at all — /healthz included, so compose's
            # health gate could not even recreate the container — and each
            # timed-out request raised again and re-armed it.
            #
            # rich is not a declared dependency, but it reaches images through
            # transitive ones and has before, so this cannot be left to whether
            # it happens to be installed.
            structlog.dev.ConsoleRenderer(
                colors=False, exception_formatter=structlog.dev.plain_traceback
            ),
        ],
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    # On the handler, not on our own call sites: the token leak came from
    # uvicorn's access logger — code we never call — and everything reaches a
    # handler.
    handler.addFilter(RedactSecrets())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    # Errors also go where a person is looking, not only into the stream.
    root.addHandler(AlertOnError())
    root.setLevel(logging.INFO)
    # uvicorn installs its own handlers; route them through ours instead so the
    # whole stream is uniform (and timestamped).
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").addFilter(QuietRoutineAccess())
    # HTTP clients log every request they make at INFO. The backend's calls to
    # the device connection alone were nine lines in ten of its output; a
    # request that fails raises, and its caller logs that.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def get_logger(name: str):  # structlog's own typing
    return structlog.get_logger(name)


def bind_context(**kwargs) -> None:
    """Attach ids to the CURRENT async context (request / turn). Every log line
    emitted within it — any module, any depth — carries them."""
    structlog.contextvars.bind_contextvars(**kwargs)


def clear_context(*keys: str) -> None:
    structlog.contextvars.unbind_contextvars(*keys)


class ResponseIntegrityAudit:
    """Did the body we promised actually leave this process?

    The `req` line logs status + duration the moment the handler returns — i.e.
    BEFORE a single byte of the body reaches the wire. So a response that the
    browser reports as `ERR_CONTENT_LENGTH_MISMATCH` (fewer bytes arrived than
    Content-Length declared) shows up here as a perfectly ordinary
    `req status=200 ms=60`, and the backend logs look innocent. That gap is
    exactly what makes an intermittent truncation impossible to place.

    This is pure ASGI (not BaseHTTPMiddleware) and mounted OUTERMOST, so it
    counts the bytes handed to the transport — after every other middleware has
    had its say. It only ever emits on an anomaly:

    - ``response truncated``: we sent fewer (or more) bytes than we declared.
      The cut is on OUR side of the proxy.
    - ``response aborted mid-body``: the send raised after headers went out —
      the connection died (peer reset, worker shutting down) while we were still
      writing. With ``proxy_buffering off`` on the /api/ location, nginx has
      already forwarded our Content-Length downstream, so the browser sees the
      mismatch rather than a clean 502.

    Silence here means the body left this process intact and the truncation
    happened further out (nginx ⇄ APISIX edge ⇄ browser).

    Responses with no Content-Length (streaming/SSE/WS) are not audited — there
    is nothing declared to compare against.
    """

    def __init__(self, app) -> None:  # ASGI app
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        log = get_logger("app.http")
        declared: int | None = None
        sent = 0
        status: int | None = None
        started = False

        async def _send(message) -> None:  # ASGI message
            nonlocal declared, sent, status, started
            if message["type"] == "http.response.start":
                started = True
                status = message.get("status")
                for key, value in message.get("headers") or ():
                    if key.lower() == b"content-length":
                        try:
                            declared = int(value)
                        except ValueError:
                            declared = None
                        break
            elif message["type"] == "http.response.body":
                sent += len(message.get("body") or b"")
            await send(message)

        path = scope.get("path", "")
        began = time.monotonic()
        try:
            await self.app(scope, receive, _send)
        except asyncio.CancelledError as cut:
            # The server gave up on this request — a release that outlasted
            # the graceful-shutdown window. No `req` line is ever written for
            # it (that one is logged when the handler returns), so without
            # this the request would leave no trace but a dropped connection.
            log.warning(
                "request cut short",
                method=scope.get("method"),
                path=path,
                ms=round((time.monotonic() - began) * 1000, 1),
                started=started,
                reason=str(cut),
            )
            raise
        except Exception:
            if started:
                log.warning(
                    "response aborted mid-body",
                    path=path,
                    status=status,
                    declared=declared,
                    sent=sent,
                )
            raise

        # A HEAD, a 204 and a 304 declare the length of a body they never
        # carry; counting their zero bytes as missing ones was a false alarm
        # every time the connection owner asked which connector is published.
        bodiless = scope.get("method") == "HEAD" or status in (204, 304)
        if declared is not None and sent != declared and not bodiless:
            log.warning(
                "response truncated",
                path=path,
                status=status,
                declared=declared,
                sent=sent,
                missing=declared - sent,
            )
