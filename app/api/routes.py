from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError
from werkzeug.exceptions import HTTPException, MethodNotAllowed, NotFound
from werkzeug.routing import Map, Rule
from werkzeug.wrappers import Request, Response

from app.config import Settings
from app.database import Database
from app.domain.errors import AppError, ForbiddenError, ValidationAppError
from app.domain.models import (
    AssignPartnerInput,
    CancelRequestInput,
    CreateAssistanceRequestInput,
    UpdateStatusInput,
)
from app.seed import ensure_seed_data, reset_to_seed_data
from app.services.assist_service import AssistService

logger = logging.getLogger("acko.roadside_assist")

MAX_JSON_BODY_BYTES = 64 * 1024  # 64 KB cap to prevent oversized payload abuse

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ALLOWED_STATIC_FILES: dict[str, tuple[str, str]] = {
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "styles.css": ("styles.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "application/javascript; charset=utf-8"),
}


class RoadsideAssistWSGIApp:
    """Werkzeug WSGI application exposing the REST API and serving the web UI."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.db = Database(self.settings.db_path)
        ensure_seed_data(self.db)
        self.service = AssistService(self.db)

        self.url_map = Map(
            [
                Rule("/", endpoint="ui_index", methods=["GET"]),
                Rule("/static/<string:filename>", endpoint="ui_static", methods=["GET"]),
                Rule("/api/v1/health", endpoint="health", methods=["GET"]),
                Rule("/api/v1/policies", endpoint="list_policies", methods=["GET"]),
                Rule("/api/v1/partners", endpoint="list_partners", methods=["GET"]),
                Rule("/api/v1/requests", endpoint="requests_collection", methods=["GET", "POST"]),
                Rule("/api/v1/requests/<string:request_id>", endpoint="get_request", methods=["GET"]),
                Rule(
                    "/api/v1/requests/<string:request_id>/eligible-partners",
                    endpoint="eligible_partners",
                    methods=["GET"],
                ),
                Rule(
                    "/api/v1/requests/<string:request_id>/assign",
                    endpoint="assign_partner",
                    methods=["POST"],
                ),
                Rule(
                    "/api/v1/requests/<string:request_id>/status",
                    endpoint="update_status",
                    methods=["PATCH", "POST"],
                ),
                Rule(
                    "/api/v1/requests/<string:request_id>/cancel",
                    endpoint="cancel_request",
                    methods=["POST"],
                ),
                Rule(
                    "/api/v1/requests/<string:request_id>/history",
                    endpoint="request_history",
                    methods=["GET"],
                ),
                Rule("/api/v1/admin/reset", endpoint="admin_reset", methods=["POST"]),
            ]
        )

    def _json_response(
        self,
        payload: dict[str, Any],
        *,
        status: int = 200,
        trace_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> Response:
        body = json.dumps(payload, ensure_ascii=False)
        headers = {
            "X-Request-ID": trace_id,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        }
        if extra_headers:
            headers.update(extra_headers)
        return Response(body, status=status, mimetype="application/json", headers=headers)

    @staticmethod
    def _parse_json_body(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
        raw = request.get_data(cache=False, as_text=False)
        if len(raw) > MAX_JSON_BODY_BYTES:
            raise AppError(
                "Request payload exceeds maximum allowed size (64 KB).",
                status_code=413,
                error_code="PAYLOAD_TOO_LARGE",
            )
        if not raw.strip():
            if allow_empty:
                return {}
            raise ValidationAppError("Request body must be a valid JSON object.")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationAppError("Malformed JSON request body.") from exc
        if not isinstance(parsed, dict):
            raise ValidationAppError("JSON request body must be an object.")
        return parsed

    @staticmethod
    def _format_pydantic_error(exc: ValidationError) -> ValidationAppError:
        fields: list[dict[str, str]] = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", [])) or "body"
            msg = err.get("msg", "Invalid value")
            fields.append({"field": loc, "message": msg})
        first_msg = fields[0]["message"] if fields else "Request validation failed."
        return ValidationAppError(
            f"Validation error: {first_msg}",
            details={"fields": fields},
        )

    # --- UI Handlers ---

    def _serve_static(self, filename: str, trace_id: str) -> Response:
        if filename not in ALLOWED_STATIC_FILES:
            return self._json_response(
                {
                    "error": {"code": "NOT_FOUND", "message": "Static asset not found."},
                    "request_id": trace_id,
                },
                status=404,
                trace_id=trace_id,
            )
        disk_name, content_type = ALLOWED_STATIC_FILES[filename]
        file_path = STATIC_DIR / disk_name
        if not file_path.is_file():
            return self._json_response(
                {
                    "error": {"code": "NOT_FOUND", "message": "Static asset missing."},
                    "request_id": trace_id,
                },
                status=404,
                trace_id=trace_id,
            )
        data = file_path.read_bytes()
        headers = {
            "X-Request-ID": trace_id,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'",
            "Cache-Control": "no-cache",
        }
        return Response(data, status=200, content_type=content_type, headers=headers)

    def handle_ui_index(self, request: Request, trace_id: str) -> Response:
        return self._serve_static("index.html", trace_id)

    def handle_ui_static(self, request: Request, trace_id: str, filename: str) -> Response:
        return self._serve_static(filename, trace_id)

    # --- API Handlers ---

    def handle_health(self, request: Request, trace_id: str) -> Response:
        db_ok = self.db.ping()
        status_code = 200 if db_ok else 503
        return self._json_response(
            {
                "status": "ok" if db_ok else "degraded",
                "database": "connected" if db_ok else "unavailable",
                "demo_reset_enabled": self.settings.allow_demo_reset,
                "request_id": trace_id,
            },
            status=status_code,
            trace_id=trace_id,
        )

    def handle_list_policies(self, request: Request, trace_id: str) -> Response:
        policies = self.service.list_policies()
        return self._json_response(
            {"policies": policies, "count": len(policies), "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_list_partners(self, request: Request, trace_id: str) -> Response:
        partners = self.service.list_partners()
        return self._json_response(
            {"partners": partners, "count": len(partners), "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_requests_collection(self, request: Request, trace_id: str) -> Response:
        if request.method == "GET":
            items = self.service.list_requests(
                policy_id=request.args.get("policy_id"),
                status=request.args.get("status"),
                pincode=request.args.get("pincode"),
                issue_type=request.args.get("issue_type"),
            )
            return self._json_response(
                {"requests": items, "count": len(items), "request_id": trace_id},
                trace_id=trace_id,
            )

        body = self._parse_json_body(request)
        try:
            validated = CreateAssistanceRequestInput.model_validate(body)
        except ValidationError as exc:
            raise self._format_pydantic_error(exc) from exc

        idempotency_key = request.headers.get("Idempotency-Key")
        created, replayed = self.service.create_request(
            validated,
            idempotency_key=idempotency_key,
        )
        status_code = 200 if replayed else 201
        extra_headers = {"X-Idempotent-Replay": "true"} if replayed else {}
        return self._json_response(
            {
                "accepted": True,
                "idempotent_replay": replayed,
                "request": created,
                "request_id": trace_id,
            },
            status=status_code,
            trace_id=trace_id,
            extra_headers=extra_headers,
        )

    def handle_get_request(self, request: Request, trace_id: str, request_id: str) -> Response:
        item = self.service.get_request(request_id)
        return self._json_response(
            {"request": item, "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_eligible_partners(self, request: Request, trace_id: str, request_id: str) -> Response:
        include_ineligible = request.args.get("include_ineligible", "false").lower() in {
            "1",
            "true",
            "yes",
        }
        data = self.service.find_eligible_partners(
            request_id,
            include_ineligible=include_ineligible,
        )
        return self._json_response(
            {**data, "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_assign_partner(self, request: Request, trace_id: str, request_id: str) -> Response:
        body = self._parse_json_body(request)
        try:
            validated = AssignPartnerInput.model_validate(body)
        except ValidationError as exc:
            raise self._format_pydantic_error(exc) from exc

        updated = self.service.assign_partner(request_id, validated)
        return self._json_response(
            {"request": updated, "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_update_status(self, request: Request, trace_id: str, request_id: str) -> Response:
        body = self._parse_json_body(request)
        try:
            validated = UpdateStatusInput.model_validate(body)
        except ValidationError as exc:
            raise self._format_pydantic_error(exc) from exc

        updated = self.service.update_status(request_id, validated)
        return self._json_response(
            {"request": updated, "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_cancel_request(self, request: Request, trace_id: str, request_id: str) -> Response:
        body = self._parse_json_body(request, allow_empty=True)
        try:
            validated = CancelRequestInput.model_validate(body)
        except ValidationError as exc:
            raise self._format_pydantic_error(exc) from exc

        updated = self.service.cancel_request(request_id, validated)
        return self._json_response(
            {"request": updated, "request_id": trace_id},
            trace_id=trace_id,
        )

    def handle_request_history(self, request: Request, trace_id: str, request_id: str) -> Response:
        history = self.service.get_request_history(request_id)
        return self._json_response(
            {
                "assistance_request_id": request_id.strip().upper(),
                "history": history,
                "count": len(history),
                "request_id": trace_id,
            },
            trace_id=trace_id,
        )

    def handle_admin_reset(self, request: Request, trace_id: str) -> Response:
        if not self.settings.allow_demo_reset:
            raise ForbiddenError(
                "Demo reset endpoint is disabled in this environment.",
                error_code="DEMO_RESET_DISABLED",
            )
        reset_to_seed_data(self.db)
        return self._json_response(
            {
                "reset": True,
                "message": "Database reset to canonical seed policies and service partners.",
                "request_id": trace_id,
            },
            trace_id=trace_id,
        )

    # --- Dispatch ---

    def dispatch_request(self, request: Request) -> Response:
        trace_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        adapter = self.url_map.bind_to_environ(request.environ)
        try:
            endpoint, values = adapter.match()
            handler: Callable[..., Response] = getattr(self, f"handle_{endpoint}")
            return handler(request, trace_id, **values)
        except AppError as exc:
            return self._json_response(
                exc.to_dict(trace_id=trace_id),
                status=exc.status_code,
                trace_id=trace_id,
            )
        except MethodNotAllowed as exc:
            return self._json_response(
                {
                    "error": {
                        "code": "METHOD_NOT_ALLOWED",
                        "message": f"Method '{request.method}' is not allowed for this route.",
                        "details": {"allowed_methods": sorted(exc.valid_methods or [])},
                    },
                    "request_id": trace_id,
                },
                status=405,
                trace_id=trace_id,
            )
        except NotFound:
            return self._json_response(
                {
                    "error": {
                        "code": "NOT_FOUND",
                        "message": f"Route '{request.path}' was not found.",
                    },
                    "request_id": trace_id,
                },
                status=404,
                trace_id=trace_id,
            )
        except HTTPException as exc:
            return self._json_response(
                {
                    "error": {
                        "code": "HTTP_ERROR",
                        "message": exc.description or "HTTP error.",
                    },
                    "request_id": trace_id,
                },
                status=exc.code or 500,
                trace_id=trace_id,
            )
        except Exception:
            logger.exception("Unhandled error while processing trace_id=%s", trace_id)
            return self._json_response(
                {
                    "error": {
                        "code": "INTERNAL_SERVER_ERROR",
                        "message": "An unexpected internal error occurred.",
                    },
                    "request_id": trace_id,
                },
                status=500,
                trace_id=trace_id,
            )

    def wsgi_app(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Any:
        request = Request(environ)
        response = self.dispatch_request(request)
        return response(environ, start_response)

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Any:
        return self.wsgi_app(environ, start_response)


def create_app(db_path: str | None = None, *, allow_demo_reset: bool | None = None) -> RoadsideAssistWSGIApp:
    base = Settings.from_env(db_path_override=db_path)
    if allow_demo_reset is not None:
        base = Settings(
            host=base.host,
            port=base.port,
            db_path=base.db_path,
            allow_demo_reset=allow_demo_reset,
            log_level=base.log_level,
        )
    return RoadsideAssistWSGIApp(settings=base)
