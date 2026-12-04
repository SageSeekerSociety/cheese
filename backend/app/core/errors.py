import contextlib
import json
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_412_PRECONDITION_FAILED,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_500_INTERNAL_SERVER_ERROR,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from app.core.device_failures import (
    CONNECTOR_UPDATING_CODE,
    DeviceCallError,
    DeviceOffline,
    LinkInterrupted,
    offline_headers,
)
from app.core.sentences import NoticeText, say


def message_key(message: object) -> dict | None:
    """The key and parameters of a message said with ``say()``, or None.

    A client shows ``error.message`` as it is; when the message is a catalog
    sentence (``app/core/sentences.py``) its key goes out beside it
    as ``error.i18n``, and the browser renders that in its reader's language."""
    return message.descriptor() if isinstance(message, NoticeText) else None


def _with_key(error: dict, message: object) -> dict:
    key = message_key(message)
    return error if key is None else {**error, "i18n": key}


def _event_error(body: dict) -> str:
    """An ``event: error`` frame for a client that asked for a stream.

    ``data`` is JSON, like every other frame on the streams we serve, and it is
    the very body the JSON branch would have answered with — the sentence as
    ``message``, plus the ``error`` object carrying ``name``, ``data`` and
    ``retryable`` (and ``i18n`` when the sentence came from ``say()``). A caller
    then tells one condition from another the same way whichever way the
    refusal arrived, instead of branching on the sentence."""
    return f"event: error\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"


class BaseError(Exception):
    """The one root of every error this server answers with.

    Each class says two things about itself, and the response carries both:

    - ``wire_name``: sent as ``error.name``, which clients switch on when the
      status alone does not say which condition it was. Left unset it is the
      class's name; a class that is renamed or folded into another sets it to
      the old name, so what clients read does not move with the code.
    - ``retryable``: whether the same request can succeed later unchanged.
      Clients read it to decide between waiting and giving up — the web
      client retries a failed GET only when this is not ``False``.

    ``code`` is deliberately not one of them: it is kept for the stable
    snake_case error code (``error.code``) that will replace class names as
    the thing clients switch on.
    """

    wire_name: str | None = None
    retryable: bool = False

    def __init__(self, status_code: int, message: str, data: Any | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.data = data

    @property
    def name(self) -> str:
        # Read off the class itself, not inherited: a subclass is a condition
        # of its own, and answers with its own name unless it freezes one.
        cls = type(self)
        return cls.__dict__.get("wire_name") or cls.__name__

    @property
    def message(self) -> str:
        return self.args[0]

    def to_response_body(self) -> dict:
        return format_error_response(
            self.status_code,
            self.args[0],
            self.name,
            data=self.data,
            retryable=self.retryable,
        )


class BadRequestError(BaseError):
    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(HTTP_400_BAD_REQUEST, message, data)


class NotFoundError(BaseError):
    def __init__(
        self, message: str = say("resourceNotFound"), data: Any | None = None
    ) -> None:
        super().__init__(HTTP_404_NOT_FOUND, message, data)

    @classmethod
    def for_resource(
        cls, resource_type: str, resource_id: int | str
    ) -> "NotFoundError":
        return cls(
            message=f"Resource {resource_type} not found",
            data={"type": resource_type, "id": resource_id},
        )


class ForbiddenError(BaseError):
    def __init__(
        self, message: str = say("accessDenied"), data: Any | None = None
    ) -> None:
        super().__init__(HTTP_403_FORBIDDEN, message, data)


class AuthenticationRequiredError(BaseError):
    def __init__(
        self, message: str = say("signInRequired"), data: Any | None = None
    ) -> None:
        super().__init__(HTTP_401_UNAUTHORIZED, message, data)


class ConflictError(BaseError):
    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(HTTP_409_CONFLICT, message, data)


class PreconditionFailedError(BaseError):
    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(HTTP_412_PRECONDITION_FAILED, message, data)


class UnprocessableEntityError(BaseError):
    def __init__(self, message: str, data: Any | None = None) -> None:
        super().__init__(HTTP_422_UNPROCESSABLE_CONTENT, message, data)


class InternalServerError(BaseError):
    def __init__(self, message: str = say("serverInternalError")) -> None:
        super().__init__(HTTP_500_INTERNAL_SERVER_ERROR, message, None)


class AccessDeniedError(ForbiddenError):
    def __init__(
        self,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: int | str | None = None,
    ) -> None:
        data: dict[str, Any] = {}
        if action:
            data["action"] = action
        if resource_type:
            data["resourceType"] = resource_type
        if resource_id is not None:
            data["resourceId"] = resource_id
        super().__init__(message=say("accessDenied"), data=data or None)


class PermissionDeniedError(ForbiddenError):
    def __init__(
        self, message: str = say("permissionDenied"), data: Any | None = None
    ) -> None:
        super().__init__(message, data)


class SudoRequiredError(ForbiddenError):
    """This operation needs a fresh re-authentication, not just a session.

    Distinct from a plain 403 because the client's answer is different: there
    is nothing wrong with who is asking, so the fix is to send them through
    the re-authentication screen and retry, not to tell them they lack
    permission. The class name travels in the response body, which is what
    the web client keys on.
    """


class TokenExpiredError(BaseError):
    def __init__(self, message: str = say("tokenExpired")) -> None:
        super().__init__(HTTP_401_UNAUTHORIZED, message, None)


class InvalidTokenError(BaseError):
    def __init__(self, message: str = say("invalidToken")) -> None:
        super().__init__(HTTP_401_UNAUTHORIZED, message, None)


class NameAlreadyExistsError(ConflictError):
    def __init__(self, resource_type: str, name: str) -> None:
        super().__init__(
            message=f"{resource_type} with name {name} already exists",
            data={"type": resource_type, "name": name},
        )


class QuotaExceededError(BaseError):
    def __init__(self, message: str = say("quotaExceeded")) -> None:
        super().__init__(HTTP_429_TOO_MANY_REQUESTS, message, None)


class SystemBusyError(BaseError):
    def __init__(
        self,
        message: str = say("systemBusy"),
        data: Any | None = None,
    ) -> None:
        super().__init__(HTTP_503_SERVICE_UNAVAILABLE, message, data)


class UpstreamUnavailableError(BaseError):
    """Something we depend on is not there to answer: a gateway, a forge, a
    model pool. Not retryable by default — most of these are a missing or
    refused configuration, which waiting does not fix; a subclass for an
    outage that passes on its own says ``retryable = True``."""

    def __init__(
        self, message: str = say("upstreamUnavailable"), data: Any | None = None
    ) -> None:
        super().__init__(HTTP_503_SERVICE_UNAVAILABLE, message, data)


class GatewayTimeoutError(BaseError):
    """Something we called did not answer in time. Not a fault of this server,
    and a 500 says it was — see the execution route and `device_connection_app`.

    Not retryable: the one call that raises it (an execution, a POST) may
    or may not have run, so sending it again is not the same request."""

    def __init__(self, message: str = say("gatewayTimeout")) -> None:
        super().__init__(HTTP_504_GATEWAY_TIMEOUT, message, None)


def format_error_response(
    status_code: int,
    message: str,
    name: str = "Error",
    *,
    data: Any | None = None,
    retryable: bool = False,
) -> dict:
    """The envelope every client of ours parses, built for every exception
    handler here (a few routes that answer without raising still write their
    own; they are listed in docs/manual/dev/backend-app.md).

    ``name`` is what a caller switches on when the status alone does not say
    which condition it was. The top-level ``message`` is the sentence alone:
    the web client shows it as it is (``refusalWords``), so a class name in
    front of it reached the screen. There is no top-level ``data``: a refusal
    carries nothing of what was asked for, and what it does carry about
    itself is ``error.data``."""
    return {
        "code": status_code,
        "message": message,
        "error": _with_key(
            {
                "name": name,
                "message": message,
                "data": data,
                "retryable": retryable,
            },
            message,
        ),
    }


async def base_error_handler(
    request: Request, exc: BaseError
) -> JSONResponse | PlainTextResponse:
    accept = request.headers.get("accept") or ""
    if "text/event-stream" in accept:
        body = _event_error(exc.to_response_body())
        return PlainTextResponse(
            content=body, status_code=exc.status_code, media_type="text/event-stream"
        )
    return JSONResponse(status_code=exc.status_code, content=exc.to_response_body())


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse | PlainTextResponse:
    accept = request.headers.get("accept") or ""
    detail = exc.detail if isinstance(exc.detail, str) else "HTTP error"
    # Whoever attached headers to the exception meant them to arrive. FastAPI's
    # own handler forwards `exc.headers`; this one replaces that handler, and
    # dropped them. The single place in this codebase that uses them is how the
    # connection owner says WHICH device went offline
    # (device_connection_app.py), so `DeviceOffline` never survived the trip:
    # the client read a 409 with no `X-Device-Id`, and an offline machine
    # arrived as a generic transport error instead. `pi/channel.py` treats those
    # two differently on purpose — 「not something waiting fixes」 — so a room
    # whose machine was simply off spent the full 120s startup wait retrying a
    # ping to a machine that was not there, and then failed under a name that
    # did not mention it.
    headers = getattr(exc, "headers", None)
    if "text/event-stream" in accept:
        body = _event_error(
            format_error_response(status_code=exc.status_code, message=detail)
        )
        return PlainTextResponse(
            content=body,
            status_code=exc.status_code,
            media_type="text/event-stream",
            headers=headers,
        )
    return JSONResponse(
        status_code=exc.status_code,
        content=format_error_response(status_code=exc.status_code, message=detail),
        headers=headers,
    )


def _validator_sentence(exc: RequestValidationError) -> str | None:
    """The first sentence a validator refused with, said with ``say()``.

    A rule a person can break from a form (an environment variable's name, a
    quote with no message) is raised as ``ValueError(say(...))``; its sentence
    is the answer, with its key, instead of the generic one. Pydantic keeps the
    raised exception in ``ctx["error"]``."""
    for error in exc.errors():
        cause = (error.get("ctx") or {}).get("error")
        said = cause.args[0] if isinstance(cause, Exception) and cause.args else None
        if isinstance(said, str) and message_key(said) is not None:
            return said
    return None


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse | PlainTextResponse:
    accept = request.headers.get("accept") or ""
    message = _validator_sentence(exc) or say("invalidRequestParameters")
    # A validator's own `raise ValueError(...)` travels in `ctx["error"]` as the
    # exception object, which `JSONResponse` cannot serialize: the handler then
    # raised, and any body refused by a custom validator answered 500. Its
    # sentence is what the caller needs, so it goes out as text.
    # Each error's ``input`` is left out: it is what the caller sent (for a
    # missing field, the whole body around it), so it would echo a password or
    # an App Secret back into a response, the browser's tools and any log of
    # it. Where the refusal is and why (``loc``, ``msg``, ``type``) is enough.
    errors = [
        {key: value for key, value in error.items() if key != "input"}
        for error in exc.errors()
    ]
    data = {"details": jsonable_encoder(errors, custom_encoder={Exception: str})}
    body = BadRequestError(message, data=data).to_response_body()
    if "text/event-stream" in accept:
        return PlainTextResponse(
            content=_event_error(body),
            status_code=HTTP_400_BAD_REQUEST,
            media_type="text/event-stream",
        )
    return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content=body)


# ---------------------------------------------------------------------------
# The deprecated AppError family, kept until its call sites have moved to the
# BaseError classes above (see AppError).
# ---------------------------------------------------------------------------
from fastapi import FastAPI  # noqa: E402

from app.core.obs import get_logger  # noqa: E402

_log = get_logger("app.errors")


class AppError(BaseError):
    """Deprecated: raise the BaseError class each subclass names instead.

    What is left of the second error framework the cheesex merge brought in.
    Each subclass is already the BaseError class it is being replaced by
    (ValidationError is an UnprocessableEntityError, and so on), so an
    ``except`` written for either catches both while the raises move over one
    domain at a time. What AppError keeps is its constructor — the message
    may be left out, and the class's ``message`` stands in.
    """

    status_code: int = HTTP_400_BAD_REQUEST
    message: str = "Bad request"  # type: ignore[assignment]

    def __init__(self, message: str | None = None) -> None:
        if message is not None:
            self.message = message
        # Not super(): the next class in a subclass's MRO is its replacement,
        # whose constructor takes (message, data).
        BaseError.__init__(self, type(self).status_code, self.message, None)


class ValidationError(AppError, UnprocessableEntityError):
    """Deprecated, and shadows pydantic's: raise UnprocessableEntityError."""

    status_code = HTTP_422_UNPROCESSABLE_CONTENT
    message = "Validation failed"


class UnauthorizedError(AppError, AuthenticationRequiredError):
    """Deprecated: raise AuthenticationRequiredError."""

    status_code = HTTP_401_UNAUTHORIZED
    message = "Unauthorized"


class GatewayUnavailableError(AppError, UpstreamUnavailableError):
    """Deprecated: raise UpstreamUnavailableError."""

    status_code = HTTP_503_SERVICE_UNAVAILABLE
    message = "AI gateway unavailable"


def closing_the_socket(handler):  # type: ignore[no-untyped-def]
    """The same handler, over a WebSocket connection: close it, answer nothing.

    A handler's answer is an HTTP response, and Starlette sends whatever a
    handler returns down the connection the exception came from — on a socket
    already accepted that is `websocket.http.response.start`, which uvicorn
    refuses with 「Expected ASGI message 'websocket.send' or 'websocket.close'」
    and logs as an application error. The connection owner hit it 1143 times
    on 2026-09-19 for one machine whose link died between `accept` and the
    welcome frame: `attach_device` raised DeviceOffline into the `/agent`
    route, the DeviceOffline handler answered 409, and the 409 had nowhere to
    go. Each one an alert, for a link that was simply already gone.

    Nothing about the condition changes: the socket is closed (a policy
    refusal before `accept` still arrives as the 403 it always was), the
    failure is logged once at WARNING with its name, and no response is sent.
    """

    async def handle(conn: Request, exc: Exception):  # type: ignore[no-untyped-def]
        if conn.scope["type"] != "websocket":
            return await handler(conn, exc)
        _log.warning(
            "websocket_closed_on_error",
            path=conn.url.path,
            error=type(exc).__name__,
            detail=str(exc)[:200],
        )
        with contextlib.suppress(Exception):  # the peer may be the one that left
            await conn.close(code=1011)  # type: ignore[attr-defined]
        return None

    return handle


def register_exception_handlers(app: FastAPI) -> None:
    """Register the error handlers: the BaseError family (AppError included),
    HTTP and request-validation errors, the device-link conditions, and the
    catch-all. Shared by main.py and the connection owner."""

    async def _handle_device_offline(_: Request, exc: DeviceOffline) -> JSONResponse:
        """A machine that is off is an answer, not a fault of this server.

        It was reaching the catch-all below, so a laptop somebody closed came
        out as 500「服务器内部错误」 and, because an unhandled exception is
        logged on three separate ways out, as three alerts. Over the first 15
        hours of the alert channel that one condition was 162 of 600 messages —
        more than a quarter of everything the channel said, for a state with
        nothing to fix.

        409 with `X-Device-Id` is what the connection owner already answers on
        its own RPC path (`device_connection_app.call`), and what the clients
        already read to tell 「the machine is not there」 from 「the call went
        wrong」 — waiting fixes the second and never the first.
        """
        interrupted = isinstance(exc, LinkInterrupted)
        _log.warning(
            "device_link_interrupted" if interrupted else "device_offline",
            device=exc.device_id,
        )
        return JSONResponse(
            status_code=HTTP_409_CONFLICT,
            content=format_error_response(
                status_code=HTTP_409_CONFLICT,
                message=say(
                    "deviceLinkInterrupted" if interrupted else "deviceOffline",
                    device=exc.device_id,
                ),
                name="LinkInterrupted" if interrupted else "DeviceOffline",
            ),
            headers=offline_headers(exc),
        )

    async def _handle_device_call_error(
        request: Request, exc: DeviceCallError
    ) -> JSONResponse:
        """The machine answered, and its answer was a failure of its own.

        The words are the machine's — 「dial unix …sock: no such file」, 「lstat
        …/.cheese/executor: no such file」 — and they are what the person in
        the room can act on, so they travel: `name` says which condition this
        was and `message` carries them. 502 because the failure is on the far
        side of a gateway this process is; 500「服务器内部错误」 said the
        opposite, in both processes at once, and hid the words.

        The connection owner and the business backend share this registration
        (device_connection_app.py, main.py): the owner is what turns the hub's
        exception into the wire, and `DeviceHubRPC._request` turns the wire back
        into the same exception, so a caller reads one type whichever side of
        the owner it runs on.

        Relayed through the owner, the failure is logged at INFO: the same
        exception reaches the caller, and only the caller knows whether it was
        expected — a session's greeting asks a runner whose state is not there
        yet, and an idle session's runner is gone by design. The caller logs
        what it did not expect, and a public route that fails still warns here.
        """
        relayed = request.url.path.startswith("/internal/device-connection/")
        (_log.info if relayed else _log.warning)(
            "device_call_failed",
            path=request.url.path,
            method=request.method,
            error=str(exc),
        )
        said = exc.args[0] if exc.args else ""
        if (
            not isinstance(said, NoticeText)
            and exc.failure_code == CONNECTOR_UPDATING_CODE
        ):
            # Relayed through the connection owner, the sentence arrives as
            # words; its code says which it was.
            said = say("connectorStillUpdating")
        content = format_error_response(
            status_code=HTTP_502_BAD_GATEWAY,
            message=said if isinstance(said, NoticeText) else str(exc),
            name="DeviceCallError",
        )
        if exc.failure_code is not None:
            content["error"]["failure_code"] = exc.failure_code
        return JSONResponse(status_code=HTTP_502_BAD_GATEWAY, content=content)

    async def _handle_client_disconnect(
        request: Request, _: ClientDisconnect
    ) -> JSONResponse:
        """The browser hung up while we were reading its request.

        Nothing failed here and nobody is left to answer: a tab closed
        mid-upload raises this, and answering 500 tells a client that is gone
        about a fault that did not happen — while the log line and its three
        alerts describe our own server to whoever is on call. Registered rather
        than caught in the handler below because a handler registered for a
        specific type runs INSIDE the request middleware, so the request log
        never sees a failure either.
        """
        _log.info("client_disconnected", path=request.url.path, method=request.method)
        return JSONResponse(
            status_code=499,
            content=format_error_response(
                status_code=499,
                message=say("clientDisconnected"),
                name="ClientDisconnect",
            ),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        """Anything no handler above claimed.

        Without this, Starlette answers with a 21-byte ``Internal Server Error``
        in plain text — a shape no client of ours can read, from a failure
        nobody logged. The two facts that make such a 500 diagnosable are the
        traceback in the backend's log and the same ``{code, message, error}``
        envelope every other error uses, so the frontend reports 「出错了」
        rather than parsing a JSON that isn't there.

        The message is deliberately generic: what actually went wrong belongs in
        the log, not in a response to whoever asked."""
        _log.exception(
            "unhandled_error",
            path=request.url.path,
            method=request.method,
            error=type(exc).__name__,
        )
        message = say("serverInternalError")
        return JSONResponse(
            status_code=HTTP_500_INTERNAL_SERVER_ERROR,
            content=format_error_response(
                HTTP_500_INTERNAL_SERVER_ERROR, message, "InternalServerError"
            ),
        )

    for exc_type, handler in (
        (DeviceOffline, _handle_device_offline),
        (DeviceCallError, _handle_device_call_error),
        (ClientDisconnect, _handle_client_disconnect),
        (BaseError, base_error_handler),
        (StarletteHTTPException, http_exception_handler),
        (RequestValidationError, validation_exception_handler),
    ):
        app.add_exception_handler(exc_type, closing_the_socket(handler))  # type: ignore[arg-type]
