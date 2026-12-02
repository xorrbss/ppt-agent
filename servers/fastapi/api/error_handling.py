import logging
import uuid
from collections import deque
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from models.api_error_model import APIErrorEnvelope, APIErrorModel
from services.workspace_error_registry import (
    WorkspaceAPIException,
    resolve_workspace_error,
)
from utils.owner_context import (
    OWNER_CONTEXT_REQUIRED_CODE,
    OwnerContextRequiredError,
)


REQUEST_ID_HEADER = "X-Request-ID"
CORRELATION_ID_HEADER = "X-Correlation-ID"
_MAX_REQUEST_ID_LENGTH = 128
_LOGGER = logging.getLogger(__name__)


def _diagnostic_name(value: str) -> str:
    return "".join(char for char in value if char.isascii()
                   and (char.isalnum() or char in "_.-"))[:96] or "unknown"


def _log_unhandled_exception(request: Request, exception: Exception) -> None:
    # Traceback frames only: never format the exception, source lines or locals.
    call_sites = deque(maxlen=8)
    current = exception.__traceback__
    while current is not None:
        code = current.tb_frame.f_code
        filename = code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
        call_sites.append({"file": _diagnostic_name(filename),
                           "function": _diagnostic_name(code.co_name),
                           "line": current.tb_lineno})
        current = current.tb_next
    _LOGGER.error(
        "api_unhandled_exception request_id=%s exception_type=%s call_sites=%s",
        get_request_id(request), _diagnostic_name(type(exception).__name__), list(call_sites),
        exc_info=False, stack_info=False,
    )


def _safe_request_id(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > _MAX_REQUEST_ID_LENGTH:
        return None
    if not candidate.isascii() or any(ord(char) < 32 for char in candidate):
        return None
    return candidate


def get_request_id(request: Request) -> str:
    existing = _safe_request_id(getattr(request.state, "request_id", None))
    if existing:
        return existing

    request_id = _safe_request_id(request.headers.get(REQUEST_ID_HEADER))
    if not request_id:
        request_id = _safe_request_id(request.headers.get(CORRELATION_ID_HEADER))
    request_id = request_id or str(uuid.uuid4())
    request.state.request_id = request_id
    return request_id


def _error_response(
    request: Request,
    exception: Exception,
    *,
    status_code: int,
    detail: object,
    code: Optional[str] = None,
    message: Optional[str] = None,
    safe_message: Optional[str] = None,
    retryable: Optional[bool] = None,
    headers: Optional[dict[str, str]] = None,
) -> JSONResponse:
    request_id = get_request_id(request)
    error = APIErrorModel.from_exception(
        HTTPException(status_code=status_code, detail=detail),
        request_id=request_id,
        code=code,
        message=message,
        safe_message=safe_message,
        retryable=retryable,
    )
    body = APIErrorEnvelope(
        detail=detail,
        error=error,
        request_id=request_id,
    )
    response_headers = dict(headers or {})
    response_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json", exclude_none=True),
        headers=response_headers,
    )


async def _http_exception_handler(
    request: Request, exception: HTTPException
) -> JSONResponse:
    if isinstance(exception, WorkspaceAPIException) or _is_workspace_request(request):
        definition = resolve_workspace_error(
            getattr(exception, "code", exception.detail),
            status_code=exception.status_code,
            retryable=getattr(exception, "retryable", None),
        )
        return _error_response(
            request,
            exception,
            status_code=definition.status_code,
            detail=definition.code,
            code=definition.code,
            message=definition.safe_message,
            safe_message=definition.safe_message,
            retryable=definition.retryable,
            headers=exception.headers,
        )
    return _error_response(
        request,
        exception,
        status_code=exception.status_code,
        detail=exception.detail,
        headers=exception.headers,
    )


async def _validation_exception_handler(
    request: Request, exception: RequestValidationError
) -> JSONResponse:
    if _is_workspace_request(request):
        definition = resolve_workspace_error("request_validation_error")
        # Pydantic errors can include submitted values.  Workspace prompts and
        # metadata are private, so expose only the typed public contract.
        return _error_response(
            request,
            exception,
            status_code=definition.status_code,
            detail=definition.code,
            code=definition.code,
            message=definition.safe_message,
            safe_message=definition.safe_message,
            retryable=definition.retryable,
        )
    # Pydantic model-validator errors can carry the original ``ValueError``
    # object in ``ctx``. Passing that object directly to JSONResponse raises a
    # second serialization exception and turns an actionable 422 into an
    # opaque 500. Keep the public validation location/message/type only; this
    # also avoids reflecting submitted deck text or asset payloads.
    public_errors = [
        {
            key: value
            for key, value in error.items()
            if key in {"type", "loc", "msg"}
        }
        for error in exception.errors()
    ]
    return _error_response(
        request,
        exception,
        status_code=422,
        detail=public_errors,
        code="request_validation_error",
        message="Request validation failed",
    )


async def _owner_context_required_handler(
    request: Request, exception: OwnerContextRequiredError
) -> JSONResponse:
    """Refuse an identity-less request instead of leaking an ORM traceback.

    The fail-closed guard fires deep inside the session hooks, so without this
    handler a refusal surfaced as a 500 with an internal stack trace.
    """
    message = "Owner context is required for this request"
    return _error_response(
        request,
        exception,
        status_code=403,
        detail=OWNER_CONTEXT_REQUIRED_CODE,
        code=OWNER_CONTEXT_REQUIRED_CODE,
        message=message,
        safe_message=message,
        retryable=False,
    )


async def _unhandled_exception_handler(
    request: Request, exception: Exception
) -> JSONResponse:
    try:
        _log_unhandled_exception(request, exception)
    except Exception:
        # Diagnostics must not replace the original public error response.
        pass
    # Do not expose provider responses, prompts, filesystem paths, or credentials.
    if _is_workspace_request(request):
        definition = resolve_workspace_error("internal_server_error")
        return _error_response(
            request,
            exception,
            status_code=definition.status_code,
            detail=definition.code,
            code=definition.code,
            message=definition.safe_message,
            safe_message=definition.safe_message,
            retryable=definition.retryable,
        )
    return _error_response(
        request,
        exception,
        status_code=500,
        detail="Internal server error",
        code="internal_server_error",
    )


def _is_workspace_request(request: Request) -> bool:
    path = request.url.path.rstrip("/")
    return path == "/workspace" or "/workspace/" in f"{path}/"


def install_api_error_handling(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next) -> Response:
        request_id = get_request_id(request)
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response

    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    # Registered before the catch-all: Starlette resolves a handler by walking
    # the exception's MRO, so the specific class wins over ``Exception``.
    app.add_exception_handler(
        OwnerContextRequiredError, _owner_context_required_handler
    )
    app.add_exception_handler(Exception, _unhandled_exception_handler)
