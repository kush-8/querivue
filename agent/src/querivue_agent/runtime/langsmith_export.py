"""Explicit, redacted LangSmith export for locally persisted traces."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

try:
    from langsmith import Client as LangSmithClient
except ImportError:
    LangSmithClient = None  # type: ignore[assignment]


LANGSMITH_US_ENDPOINT = "https://api.smith.langchain.com"
LANGSMITH_AGENT_ID = "querivue"
LANGSMITH_AGENT_ENVIRONMENT = "local"

_EXPORTED_EVENT_TYPES = frozenset(
    {
        "run_start",
        "run_end",
        "invocation_start",
        "invocation_end",
        "model_call",
        "model_response",
        "tool_call",
        "tool_result",
        "budget_check",
        "budget_admitted",
        "budget_denied",
        "queue_decision",
        "evidence_published",
        "review_verdict",
        "clarification_request",
        "clarification_reply",
        "checkpoint_save",
        "checkpoint_restore",
        "error",
    }
)
# Payload string fields exported verbatim after length/traversal caps.
_TEXT_FIELDS = ("model", "provider", "method", "event_type", "invocation_id", "role", "objective", "decision_type", "evidence_type", "evidence_id")
# Payload scalar fields capped by length before export.
_CAPPED_TEXT_FIELDS = ("error", "explanation", "summary", "text")
_MAX_TEXT_LEN = 500
_MAX_EVENTS_PER_RUN = 200
_COUNT_FIELDS = frozenset(
    {
        "messages_count",
        "tools_count",
        "content_length",
        "tool_calls_count",
        "tasks_count",
        "findings_count",
        "pass_number",
        "rows",
        "columns",
        "snapshot_revision",
        "queue_revision",
    }
)
_BOOLEAN_FIELDS = frozenset(
    {"has_system_instruction", "has_content", "success", "admitted", "approved"}
)
_RUN_STATUSES = frozenset({"started", "completed", "failed"})
_TOKEN_FIELDS = frozenset(
    {
        "input",
        "output",
        "total",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    }
)


@dataclass(frozen=True)
class LangSmithEvent:
    """One event reduced to the hosted allowlist."""

    event_type: str
    metadata: dict[str, int | bool | str]


def is_langsmith_export_enabled() -> bool:
    """Return whether the exact hosted-export configuration is active."""
    return (
        os.getenv("LANGSMITH_ENABLED") == "1"
        and os.getenv("LANGSMITH_DISABLED") != "1"
        and bool(os.getenv("LANGSMITH_API_KEY", "").strip())
        and os.getenv("LANGSMITH_AGENT_ID") == LANGSMITH_AGENT_ID
        and os.getenv("LANGSMITH_AGENT_ENVIRONMENT") == LANGSMITH_AGENT_ENVIRONMENT
        and not os.getenv("LANGSMITH_PROJECT", "").strip()
        and not os.getenv("LANGCHAIN_PROJECT", "").strip()
    )


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _cost_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        cost = Decimal(value)
    except InvalidOperation:
        return None
    if not cost.is_finite() or cost < 0:
        return None
    return str(cost)


def _event_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


class LangSmithExporter:
    """Export only fixed-schema operational metadata to one agent destination."""

    def __init__(self, *, client: Any | None = None) -> None:
        if not is_langsmith_export_enabled():
            raise RuntimeError("LangSmith hosted export is not enabled")
        if client is None:
            if LangSmithClient is None:
                raise RuntimeError("langsmith package is not installed")
            client = LangSmithClient(
                api_url=LANGSMITH_US_ENDPOINT,
                api_key=os.environ["LANGSMITH_API_KEY"],
                auto_batch_tracing=False,
                omit_traced_runtime_info=True,
                info={},
                timeout_ms=5_000,
                tracing_mode="langsmith",
            )
        self._client = client

    def _sanitize_event(self, event: Any) -> LangSmithEvent | None:
        """Copy scalar values from the allowlist; never recurse into payloads."""
        event_type = getattr(event, "event_type", None)
        if not isinstance(event_type, str) or event_type not in _EXPORTED_EVENT_TYPES:
            return None

        metadata: dict[str, int | bool | str] = {}
        payload = getattr(event, "payload", None)
        if isinstance(payload, dict):
            for key in _COUNT_FIELDS:
                value = _non_negative_int(payload.get(key))
                if value is not None:
                    metadata[key] = value
            for key in _BOOLEAN_FIELDS:
                value = payload.get(key)
                if isinstance(value, bool):
                    metadata[key] = value
            status = payload.get("status")
            if (
                event_type in {"run_start", "run_end"}
                and isinstance(status, str)
                and status in _RUN_STATUSES
            ):
                metadata["status"] = status
            for key in _TEXT_FIELDS:
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    metadata[key] = value[:_MAX_TEXT_LEN]
            for key in _CAPPED_TEXT_FIELDS:
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    metadata[key] = value[:_MAX_TEXT_LEN]
            # Carry the model's actual decision through queue_decision events.
            decision = payload.get("decision")
            if isinstance(decision, str) and decision.strip():
                metadata["decision"] = decision[:_MAX_TEXT_LEN]

        duration_ms = _non_negative_int(getattr(event, "duration_ms", None))
        if duration_ms is not None:
            metadata["duration_ms"] = duration_ms

        tokens = getattr(event, "tokens", None)
        if isinstance(tokens, dict):
            for key in _TOKEN_FIELDS:
                value = _non_negative_int(tokens.get(key))
                if value is not None:
                    metadata[f"tokens_{key}"] = value

        cost_usd = _cost_string(getattr(event, "cost_usd", None))
        if cost_usd is not None:
            metadata["cost_usd"] = cost_usd

        return LangSmithEvent(event_type=event_type, metadata=metadata)

    def export_run(self, events: list[Any], *, run_metadata: dict[str, str] | None = None) -> int:
        """Export one run synchronously; failures never escape this boundary."""
        try:
            sanitized = [item for event in events if (item := self._sanitize_event(event))]
            fallback_time = datetime.now(UTC)
            event_times = [
                parsed
                for event in events
                if (parsed := _event_time(getattr(event, "timestamp", None))) is not None
            ]
            start_time = event_times[0] if event_times else fallback_time
            end_time = max(event_times[-1], start_time) if event_times else fallback_time
            self._client.create_run(
                name="querivue.agent_run",
                run_type="chain",
                inputs={},
                outputs={
                    "total_events": len(sanitized),
                    "events": [
                        {"event_type": event.event_type, **event.metadata}
                        for event in sanitized
                    ],
                },
                metadata=dict(run_metadata) if run_metadata else None,
                start_time=start_time,
                end_time=end_time,
            )
            flush = getattr(self._client, "flush", None)
            if flush is not None:
                flush(timeout=5.0)
            return len(sanitized)
        except Exception:
            return 0


def create_langsmith_exporter() -> LangSmithExporter | None:
    """Create the exporter only for the exact explicit configuration."""
    if not is_langsmith_export_enabled():
        return None
    try:
        return LangSmithExporter()
    except Exception:
        return None
