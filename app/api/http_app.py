from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re
import time
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

from pydantic import ValidationError
from redis.exceptions import RedisError
from werkzeug.exceptions import HTTPException
from werkzeug.routing import Map, Rule
from werkzeug.wrappers import Request, Response

from app.config import Settings
from app.database import Database
from app.domain.errors import AppError, ForbiddenError, RateLimitError, ValidationAppError
from app.domain.models import (
    AssignPartnerInput,
    AssistantAskInput,
    CancelRequestInput,
    CreateAssistanceRequestInput,
    IntelligenceSearchInput,
    UpdateStatusInput,
)
from app.infrastructure.embeddings.provider import EmbeddingProvider, build_embedding_provider
from app.infrastructure.llm.provider import LLMProvider, build_llm_provider
from app.infrastructure.redis.client import RedisRuntime
from app.repositories.outbox_repository import OutboxRepository
from app.seed import ensure_seed_data, reset_to_seed_data
from app.services.assist_service import AssistService
from app.services.analytics_service import AnalyticsService
from app.services.demo_analytics import DemoAnalyticsService
from app.services.intelligence_service import IntelligenceService
from app.security.auth import Principal, authenticate_request, require_roles

logger = logging.getLogger("acko.http")
MAX_JSON_BODY_BYTES = 64 * 1024
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent.parent / "knowledge_base"
_SSE_STREAM_ID_RE = re.compile(r"^(?:\$|[0-9]+-[0-9]+)$")
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
MAX_SSE_CONNECTIONS_PER_WORKER = 12


class _SSEConnectionIterator:
    """Own one SSE slot even when a client disconnects before its first frame."""

    def __init__(self, iterator: Iterator[str], slots: threading.BoundedSemaphore) -> None:
        self._iterator = iterator
        self._slots = slots
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self) -> str:
        if self._closed:
            raise StopIteration
        try:
            return next(self._iterator)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            close = getattr(self._iterator, "close", None)
            if callable(close):
                close()
        finally:
            self._slots.release()


def _format_pydantic_error(exc: ValidationError) -> ValidationAppError:
    field_errors = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        msg = err.get("msg", "Invalid value")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, ") :]
        field_errors.append({"field": loc or "body", "message": msg})
    first_msg = field_errors[0]["message"] if field_errors else "Invalid request payload."
    return ValidationAppError(
        first_msg,
        error_code="VALIDATION_ERROR",
        details={"fields": field_errors},
    )


class RoadsideAssistWSGIApp:
    """Werkzeug WSGI application exposing transactional, real-time SSE, and AI intelligence APIs."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        db: Database | None = None,
        redis_runtime: RedisRuntime | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        llm_provider: LLMProvider | None = None,
        bootstrap_seed: bool = False,
    ) -> None:
        self.settings = settings or Settings.from_env()
        if self.settings.auth_enabled and not self.settings.api_tokens:
            raise ValueError(
                "AUTH_ENABLED is true but API_TOKENS_JSON has no access tokens. "
                "Run scripts/generate_api_tokens.py and configure the generated tokens."
            )
        self.db = db or Database(
            self.settings.database_url,
            pool_size=self.settings.db_pool_size,
            max_overflow=self.settings.db_max_overflow,
            pool_timeout=self.settings.db_pool_timeout,
        )
        self.redis = redis_runtime or RedisRuntime(
            self.settings.redis_url,
            event_stream=self.settings.redis_event_stream,
            dlq_stream=self.settings.redis_dlq_stream,
            consumer_group=self.settings.redis_consumer_group,
            default_cache_ttl_seconds=self.settings.redis_cache_ttl_seconds,
        )
        self.embedding_provider = embedding_provider or build_embedding_provider(self.settings)
        self.llm_provider = llm_provider or build_llm_provider(self.settings)
        self.outbox_repo = OutboxRepository()
        # Bound long-lived SSE requests per worker; leave worker threads for API traffic.
        self._sse_slots = threading.BoundedSemaphore(MAX_SSE_CONNECTIONS_PER_WORKER)
        self.service = AssistService(
            self.db,
            outbox_repo=self.outbox_repo,
            redis_runtime=self.redis,
            cache_ttl_seconds=self.settings.redis_cache_ttl_seconds,
        )
        self.analytics = AnalyticsService(self.db)
        self.demo_analytics = DemoAnalyticsService(self.db)
        self.intelligence = IntelligenceService(
            self.db,
            embedding_provider=self.embedding_provider,
            llm_provider=self.llm_provider,
            rag_min_similarity=self.settings.rag_min_similarity,
        )

        if bootstrap_seed:
            ensure_seed_data(self.db)

        self.url_map = Map(
            [
                Rule("/", endpoint="serve_index", methods=["GET"]),
                Rule("/static/<path:filename>", endpoint="serve_static", methods=["GET"]),
                Rule("/api/v1/health", endpoint="health", methods=["GET"]),
                Rule("/api/v1/health/live", endpoint="health_live", methods=["GET"]),
                Rule("/api/v1/health/ready", endpoint="health_ready", methods=["GET"]),
                Rule("/api/v1/session", endpoint="session_info", methods=["GET"]),
                Rule("/api/v1/ops/metrics", endpoint="ops_metrics", methods=["GET"]),
                Rule("/api/v1/policies", endpoint="list_policies", methods=["GET"]),
                Rule("/api/v1/policies/<policy_id>", endpoint="get_policy", methods=["GET"]),
                Rule("/api/v1/partners", endpoint="list_partners", methods=["GET"]),
                Rule("/api/v1/partners/<partner_id>", endpoint="get_partner", methods=["GET"]),
                Rule("/api/v1/requests", endpoint="list_requests", methods=["GET"]),
                Rule("/api/v1/requests", endpoint="create_request", methods=["POST"]),
                Rule("/api/v1/requests/<request_id>", endpoint="get_request", methods=["GET"]),
                Rule("/api/v1/requests/<request_id>/history", endpoint="request_history", methods=["GET"]),
                Rule(
                    "/api/v1/requests/<request_id>/eligible-partners",
                    endpoint="eligible_partners",
                    methods=["GET"],
                ),
                Rule("/api/v1/requests/<request_id>/assign", endpoint="assign_partner", methods=["POST"]),
                Rule("/api/v1/requests/<request_id>/status", endpoint="update_status", methods=["PATCH", "POST"]),
                Rule("/api/v1/requests/<request_id>/cancel", endpoint="cancel_request", methods=["POST"]),
                Rule("/api/v1/events/stream", endpoint="events_stream", methods=["GET"]),
                Rule("/api/v1/events/recent", endpoint="events_recent", methods=["GET"]),
                Rule("/api/v1/intelligence/search", endpoint="intelligence_search", methods=["POST"]),
                Rule("/api/v1/intelligence/incidents/<incident_id>", endpoint="intelligence_incident_detail", methods=["GET"]),
                Rule("/api/v1/intelligence/compare", endpoint="intelligence_compare", methods=["POST"]),
                Rule("/api/v1/intelligence/sources/<source_id>", endpoint="intelligence_source_detail", methods=["GET"]),
                Rule("/api/v1/intelligence/ask", endpoint="intelligence_ask", methods=["POST"]),
                Rule("/api/v1/intelligence/ingest", endpoint="intelligence_ingest", methods=["POST"]),
                Rule("/api/v1/analytics/overview", endpoint="analytics_overview", methods=["GET"]),
                Rule("/api/v1/analytics/demo", endpoint="analytics_demo", methods=["GET"]),
                Rule("/api/v1/analytics/demand/trends", endpoint="analytics_trends", methods=["GET"]),
                Rule("/api/v1/analytics/demand/pincodes", endpoint="analytics_pincodes", methods=["GET"]),
                Rule("/api/v1/analytics/demand/issues", endpoint="analytics_issues", methods=["GET"]),
                Rule("/api/v1/analytics/partners/workload", endpoint="analytics_partner_workload", methods=["GET"]),
                Rule("/api/v1/analytics/forecast", endpoint="analytics_forecast", methods=["GET"]),
                Rule("/api/v1/analytics/coverage", endpoint="analytics_coverage", methods=["GET"]),
                Rule("/api/v1/admin/reset", endpoint="admin_reset", methods=["POST"]),
            ]
        )

    def _json_response(
        self,
        payload: dict[str, Any],
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> Response:
        resp_headers = {"Cache-Control": "no-store"}
        if headers:
            resp_headers.update(headers)
        return Response(
            json.dumps(payload, ensure_ascii=False),
            status=status,
            mimetype="application/json",
            headers=resp_headers,
        )

    def _parse_json_body(self, request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
        if request.content_length is not None and request.content_length > MAX_JSON_BODY_BYTES:
            raise AppError("Request payload exceeds maximum allowed size (64 KB).", status_code=413, error_code="PAYLOAD_TOO_LARGE")
        raw_bytes = request.get_data(cache=False, as_text=False)
        if len(raw_bytes) > MAX_JSON_BODY_BYTES:
            raise AppError("Request payload exceeds maximum allowed size (64 KB).", status_code=413, error_code="PAYLOAD_TOO_LARGE")
        if request.mimetype != "application/json" and not (request.mimetype and request.mimetype.endswith("+json")):
            raise AppError("Content-Type must be application/json.", status_code=415, error_code="UNSUPPORTED_MEDIA_TYPE")
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationAppError("Malformed JSON request body.") from exc
        if not raw or not raw.strip():
            if allow_empty:
                return {}
            raise ValidationAppError("Request body must be a valid JSON object.")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationAppError("Malformed JSON request body.") from exc
        if not isinstance(parsed, dict):
            raise ValidationAppError("JSON request body must be an object.")
        return parsed

    @staticmethod
    def _principal(request: Request) -> Principal:
        principal = request.environ.get("rsa.principal")
        if not isinstance(principal, Principal):
            raise AppError("Authentication context is missing.", status_code=401, error_code="UNAUTHENTICATED")
        return principal

    def _authorize(self, request: Request, endpoint: str) -> None:
        if endpoint in {"serve_index", "serve_static", "health_live", "health"}:
            return
        try:
            principal = authenticate_request(
                request,
                enabled=self.settings.auth_enabled,
                token_registry=self.settings.api_tokens,
            )
        except AppError as exc:
            if exc.status_code == 401:
                client_ip = (request.remote_addr or "local").strip()[:64]
                client_tag = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:20]
                logger.warning(
                    "authentication_failed endpoint=%s client_tag=%s",
                    endpoint,
                    client_tag,
                )
                self._enforce_rate_limit(
                    request,
                    "auth-failure",
                    limit=self.settings.auth_failure_rate_limit_per_minute,
                )
            raise
        request.environ["rsa.principal"] = principal
        access = {
            "health": {"admin", "dispatcher", "customer"},
            "health_ready": {"admin"},
            "session_info": {"admin", "dispatcher", "customer"},
            "ops_metrics": {"admin"},
            "list_policies": {"admin", "dispatcher"},
            "get_policy": {"admin", "dispatcher"},
            "list_partners": {"admin", "dispatcher"},
            "get_partner": {"admin", "dispatcher"},
            "list_requests": {"admin", "dispatcher", "customer"},
            "create_request": {"admin", "dispatcher", "customer"},
            "get_request": {"admin", "dispatcher", "customer"},
            "request_history": {"admin", "dispatcher", "customer"},
            "eligible_partners": {"admin", "dispatcher"},
            "assign_partner": {"admin", "dispatcher"},
            "update_status": {"admin", "dispatcher"},
            "cancel_request": {"admin", "dispatcher", "customer"},
            "events_stream": {"admin", "dispatcher"},
            "events_recent": {"admin", "dispatcher"},
            "intelligence_search": {"admin", "dispatcher"},
            "intelligence_incident_detail": {"admin", "dispatcher"},
            "intelligence_compare": {"admin", "dispatcher"},
            "intelligence_source_detail": {"admin", "dispatcher"},
            "intelligence_ask": {"admin", "dispatcher"},
            "intelligence_ingest": {"admin"},
            "analytics_overview": {"admin", "dispatcher"},
            "analytics_demo": {"admin", "dispatcher"},
            "analytics_trends": {"admin", "dispatcher"},
            "analytics_pincodes": {"admin", "dispatcher"},
            "analytics_issues": {"admin", "dispatcher"},
            "analytics_partner_workload": {"admin", "dispatcher"},
            "analytics_forecast": {"admin", "dispatcher"},
            "analytics_coverage": {"admin", "dispatcher"},
            "admin_reset": {"admin"},
        }
        allowed = access.get(endpoint)
        if allowed is None:
            raise AppError("No authorization policy is defined for this endpoint.", status_code=403, error_code="FORBIDDEN")
        require_roles(principal, *sorted(allowed))
        self._enforce_rate_limit(request, "api", limit=self.settings.api_rate_limit_requests_per_minute)

    def _enforce_policy_scope(self, request: Request, *, policy_id: str) -> None:
        principal = self._principal(request)
        if principal.role == "customer" and (not principal.policy_id or policy_id.strip().upper() != principal.policy_id):
            raise ForbiddenError("Customer access is restricted to the policy associated with the access token.")

    def _enforce_rate_limit(
        self, request: Request, bucket_suffix: str, *, limit: int | None = None,
        window_seconds: int = 60,
    ) -> None:
        # ProxyFix normalizes REMOTE_ADDR only for the configured trusted ingress hops.
        # Keep raw client IP addresses out of Redis keys.
        client_ip = (request.remote_addr or "local").strip()[:64]
        client_tag = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:24]
        try:
            allowed, remaining, window_s = self.redis.check_rate_limit(
                bucket=f"{client_tag}:{bucket_suffix}",
                limit=limit if limit is not None else self.settings.rate_limit_requests_per_minute,
                window_seconds=window_seconds,
                fail_closed=self.settings.environment == "production",
            )
        except RedisError as exc:
            logger.error("rate_limiter_unavailable route=%s", request.path)
            raise AppError(
                "Request protection is temporarily unavailable. Retry shortly.",
                status_code=503,
                error_code="RATE_LIMITER_UNAVAILABLE",
            ) from exc
        if not allowed:
            raise RateLimitError(
                "Too many requests. Please retry after the rate-limit window resets.",
                details={"retry_after_seconds": window_s, "remaining": remaining},
            )

    def serve_index(self, _request: Request) -> Response:
        index_path = FRONTEND_DIR / "index.html"
        if not index_path.is_file():
            return self._json_response(
                {"error": {"code": "NOT_FOUND", "message": "Frontend index.html not found."}},
                status=404,
            )
        return Response(index_path.read_bytes(), status=200, mimetype="text/html")

    def serve_static(self, _request: Request, filename: str) -> Response:
        candidate = (FRONTEND_DIR / filename).resolve()
        if FRONTEND_DIR.resolve() not in candidate.parents or not candidate.is_file():
            return self._json_response(
                {"error": {"code": "NOT_FOUND", "message": "Static asset not found."}},
                status=404,
            )
        mimetype, _ = mimetypes.guess_type(str(candidate))
        return Response(
            candidate.read_bytes(),
            status=200,
            mimetype=mimetype or "application/octet-stream",
        )

    def health_live(self, _request: Request) -> Response:
        return self._json_response({"status": "alive", "service": "acko-roadside-assist-neon"})

    def health_ready(self, _request: Request) -> Response:
        pg_ok = self.db.ping()
        pgvector_ok = self.db.has_pgvector() if pg_ok else False
        redis_ok = self.redis.ping()
        status_code = 200 if pg_ok else 503
        overall = "ok" if (pg_ok and redis_ok) else ("degraded" if pg_ok else "unavailable")
        return self._json_response(
            {
                "status": overall,
                "service": "acko-roadside-assist-neon",
                "dependencies": {
                    "postgres": {"status": "up" if pg_ok else "down", "authoritative": True},
                    "pgvector": {"status": "up" if pgvector_ok else "down"},
                    "redis": {
                        "status": "up" if redis_ok else "degraded",
                        "authoritative": False,
                        "note": "Non-authoritative cache/stream/SSE layer; core transactional writes stay available via PostgreSQL outbox.",
                    },
                },
            },
            status=status_code,
        )

    def health(self, _request: Request) -> Response:
        # Public liveness must not disclose infrastructure topology or dependency state.
        return self._json_response({
            "status": "alive",
            "service": "acko-roadside-assist-neon",
        })

    def session_info(self, request: Request) -> Response:
        principal = self._principal(request)
        workspaces = {
            "admin": ["customer", "dispatcher", "intelligence", "analytics"],
            "dispatcher": ["dispatcher", "intelligence", "analytics"],
            "customer": ["customer"],
        }.get(principal.role, [])
        return self._json_response({
            "subject": principal.subject,
            "role": principal.role,
            "token_id": principal.token_id,
            "policy_id": principal.policy_id,
            "workspaces": workspaces,
            "demo_reset_enabled": self.settings.allow_demo_reset and principal.role == "admin",
            "demo_tools_enabled": self.settings.environment in {"development", "test"} and principal.role == "admin",
        })

    def ops_metrics(self, _request: Request) -> Response:
        with self.db.read_connection() as conn:
            outbox_stats = self.outbox_repo.get_outbox_stats(conn)
        index_stats = self.intelligence.get_index_stats()
        stream_stats = self.redis.get_stream_stats()
        return self._json_response(
            {
                "outbox": outbox_stats,
                "redis_streams": stream_stats,
                "knowledge_index": index_stats,
                "embedding_model": self.embedding_provider.model_name,
                "llm_mode": "llm_rag" if self.llm_provider.is_enabled() else "extractive_grounded",
            }
        )

    def list_policies(self, _request: Request) -> Response:
        policies = self.service.list_policies()
        return self._json_response({"policies": policies, "count": len(policies)})

    def get_policy(self, _request: Request, policy_id: str) -> Response:
        return self._json_response({"policy": self.service.get_policy(policy_id)})

    def list_partners(self, _request: Request) -> Response:
        partners = self.service.list_partners()
        return self._json_response({"partners": partners, "count": len(partners)})

    def get_partner(self, _request: Request, partner_id: str) -> Response:
        return self._json_response({"partner": self.service.get_partner(partner_id)})

    def list_requests(self, request: Request) -> Response:
        principal = self._principal(request)
        requested_policy = request.args.get("policy_id")
        if principal.role == "customer":
            if requested_policy and requested_policy.strip().upper() != principal.policy_id:
                raise ForbiddenError("Customer access is restricted to the policy associated with the access token.")
            requested_policy = principal.policy_id
        items = self.service.list_requests(
            policy_id=requested_policy,
            status=request.args.get("status"),
            pincode=request.args.get("pincode"),
            issue_type=request.args.get("issue_type"),
        )
        return self._json_response({"requests": items, "count": len(items)})

    def create_request(self, request: Request) -> Response:
        self._enforce_rate_limit(
            request, "create_request", limit=self.settings.request_creation_rate_limit_per_minute
        )
        raw_body = self._parse_json_body(request)
        try:
            payload = CreateAssistanceRequestInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc

        principal = self._principal(request)
        if principal.role == "customer":
            self._enforce_policy_scope(request, policy_id=payload.policy_id)
        idempotency_key = request.headers.get("Idempotency-Key")
        created, replayed = self.service.create_request(
            payload,
            idempotency_key=idempotency_key,
            actor=f"{principal.role}:{principal.subject}",
        )
        headers = {"X-Idempotent-Replay": "true" if replayed else "false"}
        return self._json_response(
            {"request": created, "idempotent_replay": replayed, "accepted": True},
            status=200 if replayed else 201,
            headers=headers,
        )

    def get_request(self, request: Request, request_id: str) -> Response:
        record = self.service.get_request(request_id)
        self._enforce_policy_scope(request, policy_id=record["policy_id"])
        return self._json_response({"request": record})

    def request_history(self, request: Request, request_id: str) -> Response:
        record = self.service.get_request(request_id)
        self._enforce_policy_scope(request, policy_id=record["policy_id"])
        history = record.get("status_history", [])
        return self._json_response({
            "assistance_request_id": request_id.strip().upper(),
            "history": history,
            "count": len(history),
        })

    def eligible_partners(self, request: Request, request_id: str) -> Response:
        include_ineligible = request.args.get("include_ineligible", "false").lower() in {
            "1",
            "true",
            "yes",
        }
        result = self.service.find_eligible_partners(
            request_id,
            include_ineligible=include_ineligible,
        )
        result["assistance_request_id"] = result.get("request_id", request_id.strip().upper())
        return self._json_response(result)

    def assign_partner(self, request: Request, request_id: str) -> Response:
        raw_body = self._parse_json_body(request)
        try:
            payload = AssignPartnerInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc
        principal = self._principal(request)
        payload = payload.model_copy(update={"actor": f"{principal.role}:{principal.subject}"})
        return self._json_response({"request": self.service.assign_partner(request_id, payload)})

    def update_status(self, request: Request, request_id: str) -> Response:
        raw_body = self._parse_json_body(request)
        try:
            payload = UpdateStatusInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc
        principal = self._principal(request)
        payload = payload.model_copy(update={"actor": f"{principal.role}:{principal.subject}"})
        return self._json_response({"request": self.service.update_status(request_id, payload)})

    def cancel_request(self, request: Request, request_id: str) -> Response:
        record = self.service.get_request(request_id)
        self._enforce_policy_scope(request, policy_id=record["policy_id"])
        raw_body = self._parse_json_body(request, allow_empty=True)
        try:
            payload = CancelRequestInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc
        principal = self._principal(request)
        payload = payload.model_copy(update={"actor": f"{principal.role}:{principal.subject}"})
        return self._json_response({"request": self.service.cancel_request(request_id, payload)})

    def events_recent(self, request: Request) -> Response:
        raw_limit = request.args.get("limit", "20")
        if not raw_limit.isdigit():
            raise ValidationAppError("limit must be a positive integer.")
        limit = int(raw_limit)
        if not 1 <= limit <= 50:
            raise ValidationAppError("limit must be between 1 and 50.")
        with self.db.read_connection() as conn:
            events = self.outbox_repo.list_recent_events(conn, limit=limit)
        return self._json_response({"events": events, "count": len(events)})

    @staticmethod
    def _stream_id_before(left: str, right: str) -> bool:
        try:
            left_parts = tuple(int(part) for part in left.split("-", 1))
            right_parts = tuple(int(part) for part in right.split("-", 1))
            return left_parts < right_parts
        except (TypeError, ValueError):
            return False

    def _iter_sse_events(self, last_id: str, max_events_int: int | None) -> Iterator[str]:
        emitted = 0
        yield f"event: connected\\ndata: {json.dumps({'stream': self.redis.event_stream, 'last_id': last_id})}\\n\\n"
        if last_id != "$":
            bounds = self.redis.get_stream_bounds()
            oldest_id = bounds.get("oldest_id") if bounds else None
            if oldest_id and self._stream_id_before(last_id, oldest_id):
                yield f"event: replay_gap\\ndata: {json.dumps({'requested_after': last_id, 'oldest_available_id': oldest_id, 'message': 'Some older events have expired from Redis retention. Refresh canonical state from PostgreSQL.'})}\\n\\n"
        while True:
            if max_events_int is not None and emitted >= max_events_int:
                break
            if not self.redis.ping():
                yield f"event: degraded\\ndata: {json.dumps({'message': 'Redis temporarily unavailable; use polling fallback.'})}\\n\\n"
                if max_events_int is not None:
                    break
                time.sleep(3.0)
                continue
            try:
                entries = self.redis.read_stream_since(last_id=last_id, count=10, block_ms=5000)
            except Exception:
                yield ": heartbeat\\n\\n"
                if max_events_int is not None:
                    break
                time.sleep(2.0)
                continue

            if not entries:
                yield ": heartbeat\\n\\n"
                if max_events_int is not None:
                    break
                continue

            for msg_id, fields in entries:
                last_id = msg_id
                emitted += 1
                try:
                    parsed_payload = json.loads(fields.get("payload") or "{}")
                except ValueError:
                    parsed_payload = {}
                frame = {
                    "stream_id": msg_id,
                    "event_id": fields.get("event_id"),
                    "event_type": fields.get("event_type"),
                    "aggregate_id": fields.get("aggregate_id"),
                    "payload": parsed_payload,
                    "created_at": fields.get("created_at"),
                }
                yield f"id: {msg_id}\\nevent: {fields.get('event_type', 'message')}\\ndata: {json.dumps(frame)}\\n\\n"

    def events_stream(self, request: Request) -> Response:
        raw_last_id = (request.headers.get("Last-Event-ID") or request.args.get("last_id") or "$").strip()
        last_id = raw_last_id if _SSE_STREAM_ID_RE.match(raw_last_id) else "$"
        max_events = request.args.get("max_events")
        max_events_int = None
        if max_events is not None:
            if not max_events.isdigit():
                raise ValidationAppError("max_events must be an integer between 0 and 1000.")
            max_events_int = int(max_events)
            if max_events_int > 1000:
                raise ValidationAppError("max_events cannot exceed 1000.")

        if not self._sse_slots.acquire(blocking=False):
            return self._json_response(
                {
                    "error": {
                        "code": "SSE_CAPACITY_EXCEEDED",
                        "message": "The live event connection limit for this worker is reached. Retry shortly.",
                    }
                },
                status=503,
                headers={"Retry-After": "5"},
            )

        event_iterator = _SSEConnectionIterator(
            self._iter_sse_events(last_id, max_events_int), self._sse_slots
        )
        response = Response(
            event_iterator,
            status=200,
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        response.call_on_close(event_iterator.close)
        return response

    def intelligence_search(self, request: Request) -> Response:
        self._enforce_rate_limit(
            request, "intelligence", limit=self.settings.intelligence_rate_limit_per_minute
        )
        raw_body = self._parse_json_body(request)
        try:
            payload = IntelligenceSearchInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc
        result = self.intelligence.search(payload)
        return self._json_response(result)

    def intelligence_incident_detail(self, _request: Request, incident_id: str) -> Response:
        return self._json_response(self.intelligence.get_incident_detail(incident_id))

    def intelligence_source_detail(self, request: Request, source_id: str) -> Response:
        source_type = (request.args.get("source_type") or "").strip().upper()
        if not source_type:
            raise ValidationAppError("source_type query parameter is required.")
        try:
            result = self.intelligence.get_source_detail(source_type, source_id)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        return self._json_response(result)

    def intelligence_compare(self, request: Request) -> Response:
        raw_body = self._parse_json_body(request)
        incident_ids = raw_body.get("incident_ids")
        if (
            not isinstance(incident_ids, list)
            or not all(isinstance(item, str) and 1 <= len(item.strip()) <= 64 for item in incident_ids)
        ):
            raise ValidationAppError("incident_ids must be an array of incident ID strings.")
        try:
            result = self.intelligence.compare_incidents(incident_ids)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        return self._json_response(result)

    def intelligence_ask(self, request: Request) -> Response:
        self._enforce_rate_limit(request, "intelligence")
        raw_body = self._parse_json_body(request)
        try:
            payload = AssistantAskInput.model_validate(raw_body)
        except ValidationError as exc:
            raise _format_pydantic_error(exc) from exc
        result = self.intelligence.ask_assistant(payload)
        return self._json_response(result)

    def intelligence_ingest(self, request: Request) -> Response:
        self._enforce_rate_limit(
            request,
            "knowledge-ingest",
            limit=self.settings.knowledge_ingest_rate_limit_per_hour,
            window_seconds=3600,
        )
        kb_summary = self.intelligence.ingest_knowledge_directory(KNOWLEDGE_DIR)
        incident_summary = self.intelligence.backfill_completed_incidents()
        return self._json_response({"knowledge_base": kb_summary, "incidents": incident_summary})

    @staticmethod
    def _analytics_filters(request: Request) -> dict[str, str | None]:
        from datetime import date

        date_from = request.args.get("date_from") or None
        date_to = request.args.get("date_to") or None
        pincode = request.args.get("pincode") or None
        issue_type = request.args.get("issue_type") or None
        status = request.args.get("status") or None
        try:
            if date_from:
                date.fromisoformat(date_from)
            if date_to:
                date.fromisoformat(date_to)
        except ValueError as exc:
            raise ValidationAppError("Dates must use YYYY-MM-DD format.") from exc
        if date_from and date_to and date_from > date_to:
            raise ValidationAppError("date_from must be on or before date_to.")
        if date_from and date_to and (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days > 366:
            raise ValidationAppError("Analytics date range cannot exceed 367 calendar days.")
        if pincode and not re.fullmatch(r"[1-9]\d{5}", pincode):
            raise ValidationAppError("pincode must contain exactly six digits.")
        if issue_type and issue_type not in {"Battery", "Tyre", "Towing", "Lockout"}:
            raise ValidationAppError("issue_type is not supported.")
        if status and status not in {"OPEN", "ASSIGNED", "EN_ROUTE", "ARRIVED", "COMPLETED", "CANCELLED"}:
            raise ValidationAppError("status is not supported.")
        return {
            "date_from": date_from,
            "date_to": date_to,
            "pincode": pincode,
            "issue_type": issue_type,
            "status": status,
        }

    def analytics_overview(self, request: Request) -> Response:
        return self._cached_analytics_response(request, self.analytics.overview)

    def _cached_analytics_response(self, request: Request, producer: Callable[[], dict[str, Any]], *, ttl_seconds: int = 5) -> Response:
        """Short-lived cache-aside for aggregates; PostgreSQL remains authoritative."""
        version = self.redis.analytics_cache_version()
        fingerprint = hashlib.sha256(request.full_path.encode("utf-8")).hexdigest()
        key = f"rsa:cache:analytics:v{version}:{fingerprint}"
        cached = self.redis.get_json(key)
        if isinstance(cached, dict):
            return self._json_response(cached, headers={"X-Analytics-Cache": "HIT"})
        payload = producer()
        self.redis.set_json(key, payload, ttl_seconds=ttl_seconds)
        return self._json_response(payload, headers={"X-Analytics-Cache": "MISS"})

    def analytics_demo(self, request: Request) -> Response:
        if self.settings.environment == "production":
            raise AppError(
                "Synthetic analytics are disabled in the production environment.",
                status_code=404,
                error_code="NOT_FOUND",
            )
        return self._cached_analytics_response(request, self.demo_analytics.dashboard, ttl_seconds=60)


    def analytics_trends(self, request: Request) -> Response:
        filters = self._analytics_filters(request)
        granularity = request.args.get("granularity", "daily")
        try:
            result = self.analytics.demand_trends(granularity=granularity, **filters)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        return self._cached_analytics_response(request, lambda: self.analytics.demand_trends(granularity=granularity, **filters))

    def analytics_pincodes(self, request: Request) -> Response:
        filters = self._analytics_filters(request)
        raw_limit = request.args.get("limit", "20")
        if not raw_limit.isdigit():
            raise ValidationAppError("limit must be a positive integer.")
        return self._cached_analytics_response(request, lambda: self.analytics.demand_pincodes(limit=int(raw_limit), **filters))

    def analytics_issues(self, request: Request) -> Response:
        filters = self._analytics_filters(request)
        return self._cached_analytics_response(request, lambda: self.analytics.demand_issues(**filters))

    def analytics_partner_workload(self, request: Request) -> Response:
        return self._cached_analytics_response(request, self.analytics.partner_workload)

    def analytics_coverage(self, request: Request) -> Response:
        return self._cached_analytics_response(request, self.analytics.coverage_mismatch)

    def analytics_forecast(self, request: Request) -> Response:
        raw_horizon = request.args.get("horizon_days", "7")
        if not raw_horizon.isdigit():
            raise ValidationAppError("horizon_days must be an integer.")
        date_to = request.args.get("date_to") or None
        if date_to:
            try:
                from datetime import date
                date.fromisoformat(date_to)
            except ValueError as exc:
                raise ValidationAppError("date_to must use YYYY-MM-DD format.") from exc
        try:
            result = self.analytics.forecast(
                date_to=date_to,
                horizon_days=int(raw_horizon),
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        return self._cached_analytics_response(request, lambda: self.analytics.forecast(date_to=date_to, horizon_days=int(raw_horizon)))

    def admin_reset(self, _request: Request) -> Response:
        if not self.settings.allow_demo_reset:
            raise ForbiddenError(
                "Demo reset endpoint is disabled in this environment.",
                error_code="DEMO_RESET_DISABLED",
            )
        reset_to_seed_data(self.db, clear_knowledge_incidents=True)
        self.redis.invalidate_partner_cache()
        self.redis.invalidate_analytics_cache()
        return self._json_response({"status": "reset_complete"})

    def dispatch_request(self, request: Request) -> Response:
        supplied_trace_id = request.headers.get("X-Request-ID", "")
        trace_id = supplied_trace_id if _SAFE_REQUEST_ID_RE.fullmatch(supplied_trace_id) else uuid.uuid4().hex
        start = time.perf_counter()
        adapter = self.url_map.bind_to_environ(request.environ)
        try:
            endpoint, values = adapter.match()
            self._authorize(request, endpoint)
            handler: Callable[..., Response] = getattr(self, endpoint)
            response = handler(request, **values)
        except AppError as exc:
            response = self._json_response(exc.to_dict(trace_id=trace_id), status=exc.status_code)
        except HTTPException as exc:
            code = "METHOD_NOT_ALLOWED" if exc.code == 405 else "NOT_FOUND"
            response = self._json_response(
                {
                    "error": {"code": code, "message": exc.description or "HTTP error."},
                    "request_id": trace_id,
                },
                status=exc.code or 500,
            )
        except Exception as exc:
            if self.settings.environment == "production":
                logger.error(
                    "Unhandled exception trace_id=%s error_type=%s",
                    trace_id,
                    type(exc).__name__,
                )
            else:
                logger.exception("Unhandled exception trace_id=%s err=%s", trace_id, exc)
            response = self._json_response(
                {
                    "error": {
                        "code": "INTERNAL_SERVER_ERROR",
                        "message": "An unexpected server error occurred.",
                    },
                    "request_id": trace_id,
                },
                status=500,
            )

        # Keep the legacy trace identifier in JSON as well as the response header.
        if response.is_json:
            response_payload = response.get_json(silent=True)
            if isinstance(response_payload, dict):
                response_payload["request_id"] = trace_id
                response.set_data(json.dumps(response_payload, ensure_ascii=False))

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        response.headers["X-Request-ID"] = trace_id
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-DNS-Prefetch-Control"] = "off"
        response.headers["X-Download-Options"] = "noopen"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; object-src 'none'; frame-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'; img-src 'self' data:; font-src 'self'; "
            "media-src 'self'; worker-src 'none'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; upgrade-insecure-requests"
        )
        if self.settings.enable_hsts:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if response.status_code == 401:
            response.headers["WWW-Authenticate"] = 'Bearer realm="rsa-neon"'
        logger.info("%s %s -> %s (%.1fms) trace_id=%s", request.method, request.path, response.status_code, elapsed_ms, trace_id)
        return response

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]):
        request = Request(environ)
        response = self.dispatch_request(request)
        return response(environ, start_response)


def create_app(
    *,
    settings: Settings | None = None,
    db: Database | None = None,
    redis_runtime: RedisRuntime | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    llm_provider: LLMProvider | None = None,
    bootstrap_seed: bool = False,
) -> RoadsideAssistWSGIApp:
    return RoadsideAssistWSGIApp(
        settings=settings,
        db=db,
        redis_runtime=redis_runtime,
        embedding_provider=embedding_provider,
        llm_provider=llm_provider,
        bootstrap_seed=bootstrap_seed,
    )
