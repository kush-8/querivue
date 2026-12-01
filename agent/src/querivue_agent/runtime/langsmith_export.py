"""LangSmith observability export for agent runs.

Enabled by default. Can be disabled via LANGSMITH_DISABLED=1.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

try:
    from langsmith import Client as LangSmithClient
except ImportError:
    LangSmithClient = None  # type: ignore


@dataclass(frozen=True)
class LangSmithEvent:
    """Sanitized event for LangSmith export.

    Contains ONLY metadata - NO raw prompts, responses, tool arguments,
    evidence content, or other potentially sensitive data.
    """
    run_id: str
    event_type: Literal[
        "model_call",
        "model_response",
        "tool_call",
        "tool_result",
        "budget_check",
        "queue_decision",
        "evidence_published",
        "review_verdict",
        "clarification_request",
        "clarification_reply",
        "checkpoint_save",
        "checkpoint_restore",
        "error",
    ]
    metadata: dict[str, Any]


def is_langsmith_export_enabled() -> bool:
    """Check if LangSmith export is enabled (enabled by default)."""
    # Enabled by default - can be explicitly disabled via LANGSMITH_DISABLED=1
    return (
        os.getenv("LANGSMITH_DISABLED", "0") != "1"
        and os.getenv("LANGSMITH_API_KEY") is not None
    )


class LangSmithExporter:
    """Export sanitized trace events to LangSmith."""

    def __init__(self, project_name: str = "querivue-agent") -> None:
        if not is_langsmith_export_enabled():
            raise RuntimeError("LangSmith export not enabled. Set LANGSMITH_ENABLED=1 and LANGSMITH_API_KEY")

        if LangSmithClient is None:
            raise RuntimeError("langsmith package not installed. Add 'langsmith' to dependencies.")

        self._client = LangSmithClient()
        self._project_name = project_name

    def _sanitize_event(self, event) -> LangSmithEvent:
        """Convert a TraceEvent to a sanitized LangSmithEvent."""
        # Only keep metadata fields - no raw content
        metadata = {}

        # Copy safe metadata from payload
        payload = event.payload
        if isinstance(payload, dict):
            for key in ("provider", "model", "settings", "messages_count", "tools_count",
                        "has_system_instruction", "has_content", "content_length",
                        "tool_calls_count", "finish_reason", "tool_name", "arguments_keys",
                        "success", "result_summary", "purpose", "admitted", "snapshot_revision",
                        "reason", "decision_type", "tasks_count", "queue_revision",
                        "evidence_type", "evidence_id", "rows", "columns",
                        "approved", "findings_count", "pass_number", "error_type",
                        "error_message"):
                if key in payload:
                    metadata[key] = payload[key]

        # Add tokens and cost if present
        if event.tokens:
            metadata["tokens"] = event.tokens
        if event.cost_usd:
            metadata["cost_usd"] = event.cost_usd
        if event.duration_ms is not None:
            metadata["duration_ms"] = event.duration_ms

        return LangSmithEvent(
            run_id=event.run_id,
            event_type=event.event_type,
            metadata=metadata,
        )

    async def export_events(self, events: list[Any]) -> int:
        """Export a list of TraceEvents to LangSmith.

        Returns the number of events successfully exported.
        """
        exported = 0
        for event in events:
            try:
                ls_event = self._sanitize_event(event)
                # Use LangSmith's run/create API with minimal metadata
                # We create a run for each event type group, not per-event
                # to avoid overwhelming the API
                self._client.create_run(
                    name=f"{ls_event.event_type}",
                    run_type="tool",
                    inputs={"run_id": ls_event.run_id},
                    outputs={"event_type": ls_event.event_type, "metadata": ls_event.metadata},
                    project_name=self._project_name,
                )
                exported += 1
            except Exception:
                # Silently fail - observability must not break execution
                pass
        return exported

    async def export_run(self, run_id: str, events: list[Any]) -> dict[str, Any]:
        """Export a complete run as a single LangSmith run with events as metadata.

        This is the preferred approach - one run per agent execution with
        all trace events attached as metadata.
        """
        try:
            sanitized_events = [self._sanitize_event(e) for e in events]

            # Create parent run
            run = self._client.create_run(
                name="agent_run",
                run_type="chain",
                inputs={"run_id": run_id},
                outputs={
                    "total_events": len(sanitized_events),
                    "events": [
                        {"type": e.event_type, "metadata": e.metadata}
                        for e in sanitized_events
                    ],
                },
                project_name=self._project_name,
            )
            return {"run_id": run.id, "exported": len(sanitized_events)}
        except Exception as e:
            return {"error": str(e), "exported": 0}


def create_langsmith_exporter(project_name: str = "querivue-agent") -> LangSmithExporter | None:
    """Create a LangSmithExporter if enabled, otherwise return None."""
    if is_langsmith_export_enabled():
        try:
            return LangSmithExporter(project_name)
        except Exception:
            return None
    return None