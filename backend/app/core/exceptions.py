import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.core.error_catalog import PUBLIC_ERROR_CATALOG as PUBLIC_ERROR_CATALOG

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"^[A-Z0-9]{12}$")


STATUS_FALLBACK_CODES = {
    400: "bad_request",
    401: "authentication_required",
    403: "access_forbidden",
    404: "resource_not_found",
    409: "conflict",
    422: "validation_error",
    429: "too_many_requests",
    500: "unexpected_error",
    502: "service_unavailable",
    503: "service_unavailable",
    504: "service_unavailable",
}


@dataclass(slots=True)
class AppError(Exception):
    kind: str
    code: str
    detail: str
    metadata: dict[str, Any] = field(default_factory=dict)
    public_context: dict[str, Any] = field(default_factory=dict)
    public_fields: dict[str, str] = field(default_factory=dict)
    public_retryable: bool | None = None
    public_support_required: bool | None = None
    diagnostic_metadata: dict[str, Any] = field(default_factory=dict)


def new_error_reference() -> str:
    """Return the short opaque identifier shown to a user and support staff."""
    return uuid.uuid4().hex[:12].upper()


def request_reference(request: Any) -> str:
    """Reuse a safe request id, or create one at the API boundary."""
    current = getattr(request, "state", None)
    state_reference = getattr(current, "request_reference", None)
    if isinstance(state_reference, str) and REQUEST_ID_PATTERN.fullmatch(state_reference):
        return state_reference
    headers = getattr(request, "headers", {}) or {}
    incoming = headers.get(REQUEST_ID_HEADER)
    reference = (
        incoming
        if isinstance(incoming, str) and REQUEST_ID_PATTERN.fullmatch(incoming)
        else new_error_reference()
    )
    if current is not None:
        current.request_reference = reference
    return reference


def public_error_detail(
    *,
    code: str,
    reference: str,
    status_code: int,
    public_context: dict[str, Any] | None = None,
    fields: dict[str, str] | None = None,
    retryable: bool | None = None,
    support_required: bool | None = None,
) -> dict[str, Any]:
    """Build the only error shape allowed to leave the backend."""
    fallback_code = STATUS_FALLBACK_CODES.get(status_code, "unexpected_error")
    catalog = PUBLIC_ERROR_CATALOG.get(code) or PUBLIC_ERROR_CATALOG[fallback_code]
    return {
        "code": code or fallback_code,
        "message": catalog["message"],
        "reference": reference,
        "retryable": catalog.get("retryable", False) if retryable is None else retryable,
        "support_required": catalog.get("support_required", False)
        if support_required is None
        else support_required,
        "fields": fields or {},
        "context": public_context or {},
    }


def status_code_for_kind(kind: str, code: str | None = None) -> int:
    if code == "preflight_failed":
        return 400
    return {
        "bad_request": 400,
        "validation": 422,
        "not_found": 404,
        "conflict": 409,
        "forbidden": 403,
        "unauthorized": 401,
        "too_many_requests": 429,
        "unavailable": 503,
    }.get(kind, 500)
