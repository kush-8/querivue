"""Clarification Agent specialist with private subgraph for structured clarification questions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from langgraph.graph import StateGraph, START, END

from querivue_agent.contracts.inputs import ClarificationInput
from querivue_agent.contracts.responses import (
    ClarificationOutcome,
    ClarificationQuestionReady,
    ClarificationBlocked,
    ClarificationFailed,
)
from querivue_agent.contracts.content import QuestionContent, Suggestion, TextSpan, ValueSpan as ValueSpanContent, SupportTarget
from querivue_agent.runtime.models import ModelGateway


@dataclass
class ClarificationState:
    """State for the clarification subgraph."""
    input_: ClarificationInput
    invocation_id: UUID
    outcome: ClarificationOutcome | None = None
    error: str | None = None


async def generate_clarification(state: ClarificationState, model_gateway: ModelGateway) -> ClarificationState:
    """Generate a clarification question using the model gateway."""
    try:
        # Build the prompt from the contract
        prompt = _build_clarification_prompt(state.input_)

        # Call model with clarification_agent role
        response = await model_gateway.call_model(
            role="clarification_agent",
            messages=[{"role": "user", "content": prompt}],
            tools=None,
            tool_choice="none",
            system_instruction=None,
            generation_config=None,
            invocation_id=state.invocation_id,
        )

        # Parse response and create outcome
        outcome = _parse_clarification_response(response.content, state.invocation_id, state.input_)
        state.outcome = outcome

    except Exception as e:
        state.error = str(e)
        state.outcome = ClarificationFailed(
            status="failed",
            error_ref=UUID(str(uuid4())),
        )

    return state


def _build_clarification_prompt(input_: ClarificationInput) -> str:
    """Build the clarification prompt from the input contract."""
    # Extract key information from the ClarificationInput
    issue = input_.request.issue
    candidate_interpretations = input_.request.candidate_interpretations
    constraints = input_.request.constraints
    context_refs = input_.request.context_refs
    input_evidence_ids = input_.request.input_evidence_ids

    # Build context from conversation
    conversation = input_.conversation
    original_message = conversation.original_message
    linked_replies = conversation.linked_replies
    context_records = conversation.context_records

    prompt_parts = [
        f"Issue: {issue}",
        "",
        "Candidate interpretations:",
    ]

    for ci in candidate_interpretations:
        prompt_parts.append(f"  - {ci.candidate_id}: {ci.interpretation}")

    prompt_parts.extend([
        "",
        "Constraints:",
        f"  Metric definitions: {constraints.metric_definitions}",
        f"  Filters: {constraints.filters}",
        f"  Date windows: {constraints.date_windows}",
        f"  Timezone: {constraints.analysis_timezone}",
        f"  Grain: {constraints.grain}",
        f"  Units: {constraints.units}",
        "",
        "Context references:", *[f"  - {ref}" for ref in context_refs],
        "",
        "Input evidence IDs:", *[f"  - {eid}" for eid in input_evidence_ids],
        "",
        "Original question:", original_message.text,
        "",
        "INSTRUCTIONS:",
        "1. Identify the single choice whose plausible interpretations change the answer.",
        "2. Phrase one focused neutral question using supplied context and evidence.",
        "3. Offer grounded suggestions only when helpful; leave free text possible.",
        "",
        "RULES:",
        "- Tentative candidates are not confirmed definitions.",
        "- No default choice, inferred consent, unrelated bundled questions or invented numbers.",
        "- No computation, source expansion, user-intent selection or entry-policy screening.",
        "- The question does not complete the analysis, create a new run or reset limits.",
        "",
        "OUTPUT FORMAT (JSON):",
        """{
  "question": {
    "spans": [
      {"type": "text", "text": "Your question text here"}
    ],
    "supports": []
  },
  "suggestions": [
    {"option_id": "opt1", "content": {"spans": [{"type": "text", "text": "Suggestion 1"}]}, "supports": []},
    {"option_id": "opt2", "content": {"spans": [{"type": "text", "text": "Suggestion 2"}]}, "supports": []}
  ]
}""",
    ])

    return "\n".join(prompt_parts)


def _parse_clarification_response(
    content: str,
    invocation_id: UUID,
    input_: ClarificationInput,
) -> ClarificationOutcome:
    """Parse model response into ClarificationOutcome."""
    import json

    try:
        parsed = json.loads(content)

        # Build QuestionContent from parsed spans
        question_spans = []
        for span_data in parsed.get("question", {}).get("spans", []):
            if span_data.get("type") == "text":
                question_spans.append(TextSpan(kind="text", text=span_data.get("text", "")))
            elif span_data.get("type") == "value":
                # ValueSpan would need target evidence_id
                if "evidence_id" in span_data:
                    from querivue_agent.contracts.content import CellTarget
                    target = CellTarget(
                        kind="cell",
                        evidence_id=span_data.get("evidence_id", ""),
                        row_locator=span_data.get("row", 0),
                        column_ordinal=0 if not span_data.get("column", "").isdigit() else int(span_data.get("column", 0)),
                    )
                    question_spans.append(ValueSpanContent(kind="value", target=target, format="exact", text=span_data.get("text", "")))
                else:
                    question_spans.append(TextSpan(kind="text", text=span_data.get("text", "")))

        question = QuestionContent(spans=question_spans, supports=[])

        # Build suggestions
        suggestions = []
        for sug in parsed.get("suggestions", [])[:4]:  # Max 4
            sug_spans = []
            for span_data in sug.get("content", {}).get("spans", []):
                if span_data.get("type") == "text":
                    sug_spans.append(TextSpan(kind="text", text=span_data.get("text", "")))

            if sug_spans:
                option_id = sug.get("option_id", f"opt{len(suggestions)+1}")
                # Suggestion.candidate_refs is required; bind each suggestion to its own option id.
                suggestions.append(Suggestion(
                    option_id=option_id,
                    candidate_refs=[option_id],
                    content=QuestionContent(spans=sug_spans, supports=[]),
                ))

        if suggestions and len(suggestions) < 2:
            suggestions = []  # Must be empty or 2-4

        return ClarificationQuestionReady(
            status="question_ready",
            question=question,
            suggestions=suggestions,
        )

    except (json.JSONDecodeError, KeyError, ValueError) as e:
        # Return blocked on parse failure
        return ClarificationBlocked(
            status="blocked",
            explanation=f"Failed to parse clarification response: {e}",
            required_input="Valid JSON response with question and optional suggestions",
        )


def create_clarification_subgraph(model_gateway: ModelGateway) -> StateGraph:
    """Create the clarification specialist subgraph."""
    graph = StateGraph(ClarificationState)

    async def _generate(state: ClarificationState) -> ClarificationState:
        return await generate_clarification(state, model_gateway)

    graph.add_node("generate", _generate)
    graph.add_edge(START, "generate")
    graph.add_edge("generate", END)

    return graph


async def run_clarification_agent(
    input_: ClarificationInput,
    model_gateway: ModelGateway,
    invocation_id: UUID,
) -> ClarificationOutcome:
    """Run the clarification agent subgraph."""
    subgraph = create_clarification_subgraph(model_gateway)
    compiled = subgraph.compile()

    initial_state = ClarificationState(
        input_=input_,
        invocation_id=invocation_id,
    )

    result = await compiled.ainvoke(initial_state)

    if isinstance(result, dict):
        state = ClarificationState(**result)
    else:
        state = result

    return state.outcome or ClarificationFailed(
        status="failed",
        error_ref=UUID(str(uuid4())),
    )