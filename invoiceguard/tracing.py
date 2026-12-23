"""Sentry SDK 3.1.0 Agent Tracing wrapper and local JSON trace recorder.

Verified against installed ``sentry-sdk==3.1.0``:
- ``sentry_sdk.init(..., data_collection={"gen_ai": {"inputs": True, "outputs": True}}, integrations=[GoogleGenAIIntegration()])``
- ``sentry_sdk.ai.set_conversation_id(conversation_id)``
- ``sentry_sdk.start_span(name=..., attributes={"sentry.op": OP.GEN_AI_..., ...})``
- ``span.status = SpanStatus.ERROR`` (Sentry 3.1.0 removed ``Span.set_status()``;
  ``Span.status`` accepts only ``"ok"`` or ``"error"`` via ``SpanStatus``.)
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration
from sentry_sdk.traces import NoOpSpan, SpanStatus

MAX_ATTR_CHARS = 4000

RELEASE_VISION_V1 = "invoiceguard@1.0.0-vision"
RELEASE_HYBRID_V2 = "invoiceguard@2.0.0-hybrid"
RELEASE_OPENWEIGHT_L4 = "invoiceguard@2.0.0-openweight-l4"


def safe_json(value: Any, limit: int = MAX_ATTR_CHARS) -> str:
    """Serialize value compactly and bound length for span attributes."""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        text = str(value)
    if len(text) > limit:
        return text[: limit - 24] + f"... [truncated {len(text) - limit + 24} chars]"
    return text


def _set_span_status(span: Any, status: SpanStatus) -> None:
    """Set Sentry 3.1.0 span status safely (NoOpSpan exposes read-only status)."""
    if isinstance(span, NoOpSpan):
        return
    span.status = status


def init_sentry(
    dsn: str | None = None,
    release: str = "invoiceguard@0.1.0",
    environment: str = "dev",
    *,
    before_send_span: Any = None,
    transport: Any = None,
) -> bool:
    """Initialize Sentry SDK 3.x with Google GenAI auto-instrumentation.

    Returns True when a DSN is configured and Sentry is initialized, else False.
    """
    resolved_dsn = (dsn if dsn is not None else os.environ.get("SENTRY_DSN", "")).strip()
    if not resolved_dsn:
        return False

    kwargs: dict[str, Any] = {
        "dsn": resolved_dsn,
        "release": release,
        "environment": environment,
        "traces_sample_rate": 1.0,
        "data_collection": {"gen_ai": {"inputs": True, "outputs": True}},
        "integrations": [GoogleGenAIIntegration()],
    }
    if before_send_span is not None:
        kwargs["before_send_span"] = before_send_span
    if transport is not None:
        kwargs["transport"] = transport

    sentry_sdk.init(**kwargs)
    return True


@dataclass
class RecordedSpan:
    """Lightweight JSON-serializable span mirror for local comparison and HTML demo."""

    span_id: str
    parent_span_id: str | None
    op: str
    name: str
    start_ms: float
    end_ms: float = 0.0
    duration_ms: float = 0.0
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "op": self.op,
            "name": self.name,
            "start_ms": round(self.start_ms, 3),
            "end_ms": round(self.end_ms, 3),
            "duration_ms": round(self.duration_ms, 3),
            "status": self.status,
            "attributes": self.attributes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecordedSpan":
        return cls(
            span_id=str(data.get("span_id", "")),
            parent_span_id=data.get("parent_span_id"),
            op=str(data.get("op", "")),
            name=str(data.get("name", "")),
            start_ms=float(data.get("start_ms", 0.0)),
            end_ms=float(data.get("end_ms", 0.0)),
            duration_ms=float(data.get("duration_ms", 0.0)),
            status=str(data.get("status", "ok")),
            attributes=dict(data.get("attributes") or {}),
        )


@dataclass
class CaseTrace:
    """Collected metrics and waterfall spans for one invoice audit case or scan."""

    case_id: str
    conversation_id: str
    version: str
    model: str
    expected_verdict: str
    expected_error_codes: list[str]
    expected_discrepancies: int
    release: str = "invoiceguard@0.1.0"
    verdict: str = "UNKNOWN"
    accurate: bool = False
    needs_human_review: bool = False
    discrepancies_found: list[str] = field(default_factory=list)
    discrepancies_caught_count: int = 0
    duration_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    tool_calls: int = 0
    duplicate_tool_calls: int = 0
    circuit_breaker_trips: int = 0
    tool_errors: int = 0
    schema_errors: int = 0
    llm_turns: int = 0
    tool_outcomes: dict[str, int] = field(default_factory=dict)
    # Multimodal oracle verification metadata
    failure_class: str | None = None
    skew_deg: float | None = None
    dpi: int | None = None
    agent_claimed_clean: bool = False
    verifier_agree: bool | None = None
    silent_lie: bool = False
    oracle_sha256_verified: bool | None = None
    root_span_id: str | None = None
    _t0: float = field(default_factory=time.perf_counter, repr=False)
    spans: list[RecordedSpan] = field(default_factory=list)

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    def to_dict(self) -> dict[str, Any]:
        expected_total = len(self.expected_error_codes)
        caught_codes = len(set(self.discrepancies_found) & set(self.expected_error_codes))
        catch_ratio = 1.0 if expected_total == 0 else round(caught_codes / expected_total, 4)
        payload: dict[str, Any] = {
            "case_id": self.case_id,
            "conversation_id": self.conversation_id,
            "version": self.version,
            "release": self.release,
            "model": self.model,
            "verdict": self.verdict,
            "expected_verdict": self.expected_verdict,
            "accurate": self.accurate,
            "needs_human_review": self.needs_human_review,
            "discrepancies_found": self.discrepancies_found,
            "expected_error_codes": self.expected_error_codes,
            "discrepancies_caught_count": caught_codes,
            "expected_discrepancies": self.expected_discrepancies,
            "discrepancies_caught_ratio": catch_ratio,
            "duration_ms": round(self.duration_ms, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "tool_calls": self.tool_calls,
            "duplicate_tool_calls": self.duplicate_tool_calls,
            "circuit_breaker_trips": self.circuit_breaker_trips,
            "tool_errors": self.tool_errors,
            "schema_errors": self.schema_errors,
            "llm_turns": self.llm_turns,
            "tool_outcomes": dict(self.tool_outcomes),
            "agent_claimed_clean": self.agent_claimed_clean,
            "silent_lie": self.silent_lie,
            "spans": [s.to_dict() for s in self.spans],
        }
        if self.failure_class is not None:
            payload["failure_class"] = self.failure_class
        if self.skew_deg is not None:
            payload["skew_deg"] = self.skew_deg
        if self.dpi is not None:
            payload["dpi"] = self.dpi
        if self.verifier_agree is not None:
            payload["verifier_agree"] = self.verifier_agree
        if self.oracle_sha256_verified is not None:
            payload["oracle_sha256_verified"] = self.oracle_sha256_verified
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaseTrace":
        ct = cls(
            case_id=str(data["case_id"]),
            conversation_id=str(data["conversation_id"]),
            version=str(data["version"]),
            model=str(data["model"]),
            expected_verdict=str(data.get("expected_verdict", "UNKNOWN")),
            expected_error_codes=list(data.get("expected_error_codes") or []),
            expected_discrepancies=int(data.get("expected_discrepancies", 0)),
            release=str(data.get("release", "invoiceguard@0.1.0")),
            verdict=str(data.get("verdict", "UNKNOWN")),
            accurate=bool(data.get("accurate", False)),
            needs_human_review=bool(data.get("needs_human_review", False)),
            discrepancies_found=list(data.get("discrepancies_found") or []),
            discrepancies_caught_count=int(data.get("discrepancies_caught_count", 0)),
            duration_ms=float(data.get("duration_ms", 0.0)),
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            total_tokens=int(data.get("total_tokens", 0)),
            tool_calls=int(data.get("tool_calls", 0)),
            duplicate_tool_calls=int(data.get("duplicate_tool_calls", 0)),
            circuit_breaker_trips=int(data.get("circuit_breaker_trips", 0)),
            tool_errors=int(data.get("tool_errors", 0)),
            schema_errors=int(data.get("schema_errors", 0)),
            llm_turns=int(data.get("llm_turns", 0)),
            tool_outcomes={str(k): int(v) for k, v in (data.get("tool_outcomes") or {}).items()},
            failure_class=data.get("failure_class"),
            skew_deg=data.get("skew_deg"),
            dpi=data.get("dpi"),
            agent_claimed_clean=bool(data.get("agent_claimed_clean", False)),
            verifier_agree=data.get("verifier_agree"),
            silent_lie=bool(data.get("silent_lie", False)),
            oracle_sha256_verified=data.get("oracle_sha256_verified"),
            spans=[RecordedSpan.from_dict(s) for s in (data.get("spans") or [])],
        )
        root = next((s.span_id for s in ct.spans if s.parent_span_id is None), None)
        ct.root_span_id = root
        return ct


class TraceRecorder:
    """Aggregates case traces for a benchmark run and writes UTF-8 JSON."""

    def __init__(
        self,
        version: str,
        mode: str,
        model: str,
        release: str = "invoiceguard@0.1.0",
    ) -> None:
        self.version = version
        self.mode = mode  # "live" or "dry-run"
        self.model = model
        self.release = release
        self.started_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.cases: list[CaseTrace] = []

    def add_case(self, case_trace: CaseTrace) -> None:
        self.cases.append(case_trace)

    def build_summary(self) -> dict[str, Any]:
        total_cases = len(self.cases)
        accurate_cases = sum(1 for c in self.cases if c.accurate)
        expected_error_total = sum(len(c.expected_error_codes) for c in self.cases)
        caught_error_total = sum(
            len(set(c.discrepancies_found) & set(c.expected_error_codes))
            for c in self.cases
        )
        silent_lies = sum(1 for c in self.cases if c.silent_lie)
        verifier_agrees = sum(1 for c in self.cases if c.verifier_agree is True)
        schema_errors = sum(c.schema_errors for c in self.cases)
        tool_outcomes: dict[str, int] = {}
        by_failure_class: dict[str, dict[str, Any]] = {}

        for c in self.cases:
            for outcome, count in c.tool_outcomes.items():
                tool_outcomes[outcome] = tool_outcomes.get(outcome, 0) + count
            if c.failure_class:
                bucket = by_failure_class.setdefault(
                    c.failure_class,
                    {
                        "total": 0,
                        "accurate": 0,
                        "silent_lies": 0,
                        "verifier_agrees": 0,
                        "schema_errors": 0,
                        "total_tokens": 0,
                        "tool_calls": 0,
                        "total_duration_ms": 0.0,
                    },
                )
                bucket["total"] += 1
                bucket["accurate"] += int(c.accurate)
                bucket["silent_lies"] += int(c.silent_lie)
                bucket["verifier_agrees"] += int(c.verifier_agree is True)
                bucket["schema_errors"] += c.schema_errors
                bucket["total_tokens"] += c.total_tokens
                bucket["tool_calls"] += c.tool_calls
                bucket["total_duration_ms"] += c.duration_ms

        for bucket in by_failure_class.values():
            count = bucket["total"] or 1
            bucket["avg_duration_ms"] = round(bucket.pop("total_duration_ms") / count, 3)

        return {
            "total_cases": total_cases,
            "accurate_cases": accurate_cases,
            "accuracy_pct": round((accurate_cases / total_cases) * 100.0, 2) if total_cases else 0.0,
            "total_duration_ms": round(sum(c.duration_ms for c in self.cases), 3),
            "avg_duration_ms": round(sum(c.duration_ms for c in self.cases) / total_cases, 3) if total_cases else 0.0,
            "input_tokens": sum(c.input_tokens for c in self.cases),
            "output_tokens": sum(c.output_tokens for c in self.cases),
            "total_tokens": sum(c.total_tokens for c in self.cases),
            "tool_calls": sum(c.tool_calls for c in self.cases),
            "duplicate_tool_calls": sum(c.duplicate_tool_calls for c in self.cases),
            "circuit_breaker_trips": sum(c.circuit_breaker_trips for c in self.cases),
            "tool_errors": sum(c.tool_errors for c in self.cases),
            "schema_errors": schema_errors,
            "llm_turns": sum(c.llm_turns for c in self.cases),
            "expected_error_codes_total": expected_error_total,
            "caught_error_codes_total": caught_error_total,
            "silent_lies": silent_lies,
            "silent_lie_rate_pct": round((silent_lies / total_cases) * 100.0, 2) if total_cases else 0.0,
            "verifier_agrees": verifier_agrees,
            "tool_outcomes": tool_outcomes,
            "by_failure_class": by_failure_class,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.1",
            "version": self.version,
            "release": self.release,
            "mode": self.mode,
            "model": self.model,
            "started_at_utc": self.started_at_utc,
            "sentry_sdk_version": sentry_sdk.VERSION,
            "disclaimer": (
                "DRY-RUN simulated offline tokens — NOT live Gemini/Sentry metrics."
                if self.mode == "dry-run"
                else "Live API run recorded with exact model token counts."
            ),
            "summary": self.build_summary(),
            "cases": [c.to_dict() for c in self.cases],
        }

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path


@contextmanager
def trace_agent_invocation(
    *,
    agent_name: str,
    model: str,
    conversation_id: str,
    case_trace: CaseTrace,
    release: str | None = None,
) -> Iterator[Any]:
    """Emit root ``gen_ai.invoke_agent`` Sentry span bound to ``conversation_id``."""
    resolved_release = release or case_trace.release
    case_trace.release = resolved_release
    span_id = uuid.uuid4().hex[:16]
    start_ms = case_trace.elapsed_ms()
    rec = RecordedSpan(
        span_id=span_id,
        parent_span_id=None,
        op=OP.GEN_AI_INVOKE_AGENT,
        name=f"invoke_agent {agent_name}",
        start_ms=start_ms,
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": agent_name,
            "gen_ai.request.model": model,
            "gen_ai.conversation.id": conversation_id,
            "invoiceguard.case_id": case_trace.case_id,
            "invoiceguard.version": case_trace.version,
            "invoiceguard.release": resolved_release,
        },
    )
    case_trace.root_span_id = span_id
    case_trace.spans.append(rec)

    with sentry_sdk.new_scope() as scope:
        scope.set_tag("release_track", resolved_release)
        sentry_sdk.new_trace()
        sentry_sdk.ai.set_conversation_id(conversation_id)
        with sentry_sdk.start_span(
            name=f"invoke_agent {agent_name}",
            parent_span=None,
            attributes={
                "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                "sentry.origin": "manual.ai.invoiceguard",
                SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
                SPANDATA.GEN_AI_AGENT_NAME: agent_name,
                SPANDATA.GEN_AI_REQUEST_MODEL: model,
                "invoiceguard.case_id": case_trace.case_id,
                "invoiceguard.version": case_trace.version,
                "invoiceguard.release": resolved_release,
            },
        ) as span:
            try:
                yield span
                _set_span_status(span, SpanStatus.OK)
                rec.status = "ok"
            except Exception as exc:
                _set_span_status(span, SpanStatus.ERROR)
                span.set_attribute("error.type", type(exc).__name__)
                rec.status = "error"
                rec.attributes["error.type"] = type(exc).__name__
                sentry_sdk.capture_exception(exc)
                raise
            finally:
                end_ms = case_trace.elapsed_ms()
                rec.end_ms = end_ms
                rec.duration_ms = max(0.0, end_ms - start_ms)
                rec.attributes["gen_ai.usage.input_tokens"] = case_trace.input_tokens
                rec.attributes["gen_ai.usage.output_tokens"] = case_trace.output_tokens
                rec.attributes["gen_ai.usage.total_tokens"] = case_trace.total_tokens
                span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, case_trace.input_tokens)
                span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, case_trace.output_tokens)
                span.set_attribute(SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, case_trace.total_tokens)
                case_trace.duration_ms = rec.duration_ms


def _infer_tool_outcome(output: Any) -> str:
    if isinstance(output, dict):
        explicit = output.get("tool_outcome")
        if isinstance(explicit, str) and explicit:
            return explicit
        if output.get("needs_human_review"):
            return "escalated"
        if output.get("status") == "schema_error":
            return "schema_error"
    return "ok"


@contextmanager
def trace_tool_execution(
    *,
    tool_name: str,
    tool_input: dict[str, Any],
    case_trace: CaseTrace,
    extra_attributes: dict[str, Any] | None = None,
    recoverable_errors: tuple[type[BaseException], ...] = (),
) -> Iterator[dict[str, Any]]:
    """Emit sibling ``gen_ai.execute_tool`` Sentry span and record local trace entry.

    When an exception matches ``recoverable_errors`` (e.g. ``SchemaValidationError``),
    this helper marks the span as ``SpanStatus.ERROR`` with ``tool.outcome="schema_error"``,
    calls ``sentry_sdk.capture_exception(exc)``, stores a structured recovery payload
    in ``holder["output"]``, and suppresses the exception so the caller can feed it
    back to the LLM for self-healing retry.
    """
    start_ms = case_trace.elapsed_ms()
    serialized_input = safe_json(tool_input)
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": tool_name,
        "gen_ai.tool.input": serialized_input,
        "gen_ai.conversation.id": case_trace.conversation_id,
        "invoiceguard.release": case_trace.release,
    }
    if extra_attributes:
        attrs.update(extra_attributes)

    rec = RecordedSpan(
        span_id=uuid.uuid4().hex[:16],
        parent_span_id=case_trace.root_span_id,
        op=OP.GEN_AI_EXECUTE_TOOL,
        name=f"execute_tool {tool_name}",
        start_ms=start_ms,
        attributes=attrs,
    )
    case_trace.spans.append(rec)
    case_trace.tool_calls += 1

    sentry_attrs: dict[str, Any] = {
        "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
        "sentry.origin": "manual.ai.invoiceguard",
        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
        SPANDATA.GEN_AI_TOOL_NAME: tool_name,
        SPANDATA.GEN_AI_TOOL_INPUT: serialized_input,
        "invoiceguard.release": case_trace.release,
    }
    if extra_attributes:
        sentry_attrs.update(extra_attributes)

    holder: dict[str, Any] = {"output": None}
    with sentry_sdk.start_span(
        name=f"execute_tool {tool_name}",
        attributes=sentry_attrs,
    ) as span:
        try:
            yield holder
            outcome = _infer_tool_outcome(holder["output"])
            serialized_output = safe_json(holder["output"])
            span.set_attribute(SPANDATA.GEN_AI_TOOL_OUTPUT, serialized_output)
            span.set_attribute("tool.outcome", outcome)
            _set_span_status(span, SpanStatus.OK)
            rec.status = "ok"
            rec.attributes["gen_ai.tool.output"] = serialized_output
            rec.attributes["tool.outcome"] = outcome
            case_trace.tool_outcomes[outcome] = case_trace.tool_outcomes.get(outcome, 0) + 1
        except Exception as exc:
            is_schema = type(exc).__name__ == "SchemaValidationError" or (
                bool(recoverable_errors) and isinstance(exc, recoverable_errors)
            )
            outcome = "schema_error" if is_schema else "internal_error"
            _set_span_status(span, SpanStatus.ERROR)
            span.set_attribute("error.type", type(exc).__name__)
            span.set_attribute("tool.outcome", outcome)
            span.set_attribute("sentry.status_detail", "internal_error")
            rec.status = "error" if is_schema else "internal_error"
            rec.attributes["error.type"] = type(exc).__name__
            rec.attributes["error.message"] = str(exc)
            rec.attributes["tool.outcome"] = outcome
            case_trace.tool_errors += 1
            if is_schema:
                case_trace.schema_errors += 1
            case_trace.tool_outcomes[outcome] = case_trace.tool_outcomes.get(outcome, 0) + 1
            sentry_sdk.capture_exception(exc)

            if recoverable_errors and isinstance(exc, recoverable_errors):
                recovery = {
                    "status": "schema_error",
                    "tool_outcome": "schema_error",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                    "retry_hint": "Correct the tool arguments/numeric format and retry.",
                }
                holder["output"] = recovery
                serialized_recovery = safe_json(recovery)
                span.set_attribute(SPANDATA.GEN_AI_TOOL_OUTPUT, serialized_recovery)
                rec.attributes["gen_ai.tool.output"] = serialized_recovery
            else:
                raise
        finally:
            end_ms = case_trace.elapsed_ms()
            rec.end_ms = end_ms
            rec.duration_ms = max(0.0, end_ms - start_ms)


def trace_verification_oracle(
    *,
    scan_id: str,
    oracle_result: dict[str, Any],
    case_trace: CaseTrace,
) -> dict[str, Any]:
    """Emit custom ``invoiceguard.verify`` span comparing verdict against sealed oracle."""
    start_ms = case_trace.elapsed_ms()
    silent_lie = bool(oracle_result.get("silent_lie", False))
    attrs: dict[str, Any] = {
        "invoice.scan_id": scan_id,
        "invoice.failure_class": oracle_result.get("failure_class"),
        "invoice.skew_deg": oracle_result.get("skew_deg"),
        "invoice.dpi": oracle_result.get("dpi"),
        "invoice.agent_claimed_clean": bool(oracle_result.get("agent_claimed_clean", False)),
        "invoice.verifier_agree": bool(oracle_result.get("verifier_agree", False)),
        "invoice.silent_lie": silent_lie,
        "invoice.oracle_sha256_verified": bool(oracle_result.get("oracle_sha256_verified", False)),
        "invoice.expected_verdict": oracle_result.get("expected_verdict"),
        "invoice.agent_verdict": case_trace.verdict,
        "invoiceguard.release": case_trace.release,
    }
    rec = RecordedSpan(
        span_id=uuid.uuid4().hex[:16],
        parent_span_id=case_trace.root_span_id,
        op="invoiceguard.verify",
        name=f"verify {scan_id}",
        start_ms=start_ms,
        status="error" if silent_lie else "ok",
        attributes=attrs,
    )

    sentry_attrs: dict[str, Any] = {
        "sentry.op": "invoiceguard.verify",
        "sentry.origin": "manual.ai.invoiceguard",
        **{k: v for k, v in attrs.items() if v is not None},
    }
    with sentry_sdk.start_span(name=f"verify {scan_id}", attributes=sentry_attrs) as span:
        _set_span_status(span, SpanStatus.ERROR if silent_lie else SpanStatus.OK)

    end_ms = case_trace.elapsed_ms()
    rec.end_ms = end_ms
    rec.duration_ms = max(0.0, end_ms - start_ms)
    case_trace.spans.append(rec)

    case_trace.failure_class = oracle_result.get("failure_class")
    case_trace.skew_deg = oracle_result.get("skew_deg")
    case_trace.dpi = oracle_result.get("dpi")
    case_trace.agent_claimed_clean = bool(oracle_result.get("agent_claimed_clean", False))
    case_trace.verifier_agree = bool(oracle_result.get("verifier_agree", False))
    case_trace.silent_lie = silent_lie
    case_trace.oracle_sha256_verified = bool(oracle_result.get("oracle_sha256_verified", False))
    return oracle_result


@contextmanager
def trace_chat_span(
    *,
    model: str,
    provider_name: str,
    case_trace: CaseTrace,
    mode: str = "live",
) -> Iterator[dict[str, Any]]:
    """Emit manual ``gen_ai.chat`` span (used by local open-weight runners)."""
    start_ms = case_trace.elapsed_ms()
    holder: dict[str, Any] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "tool_calls_emitted": [],
    }
    with sentry_sdk.start_span(
        name=f"chat {model}",
        attributes={
            "sentry.op": OP.GEN_AI_CHAT,
            "sentry.origin": "manual.ai.invoiceguard",
            SPANDATA.GEN_AI_OPERATION_NAME: "chat",
            SPANDATA.GEN_AI_PROVIDER_NAME: provider_name,
            SPANDATA.GEN_AI_REQUEST_MODEL: model,
            "invoiceguard.release": case_trace.release,
            "invoiceguard.mode": mode,
        },
    ) as span:
        try:
            yield holder
            _set_span_status(span, SpanStatus.OK)
        except Exception as exc:
            _set_span_status(span, SpanStatus.ERROR)
            span.set_attribute("error.type", type(exc).__name__)
            sentry_sdk.capture_exception(exc)
            raise
        finally:
            end_ms = case_trace.elapsed_ms()
            in_tok = int(holder.get("input_tokens", 0))
            out_tok = int(holder.get("output_tokens", 0))
            tot_tok = int(holder.get("total_tokens", in_tok + out_tok))
            span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, in_tok)
            span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, out_tok)
            span.set_attribute(SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, tot_tok)
            record_llm_turn(
                case_trace=case_trace,
                model=model,
                start_ms=start_ms,
                end_ms=end_ms,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
                tool_calls_emitted=list(holder.get("tool_calls_emitted", [])),
                mode=mode,
                provider_name=provider_name,
            )


def record_llm_turn(
    *,
    case_trace: CaseTrace,
    model: str,
    start_ms: float,
    end_ms: float,
    input_tokens: int,
    output_tokens: int,
    total_tokens: int,
    tool_calls_emitted: list[str],
    mode: str,
    provider_name: str | None = None,
) -> None:
    """Record an LLM turn locally (live Gemini spans come from GoogleGenAIIntegration)."""
    case_trace.llm_turns += 1
    case_trace.input_tokens += input_tokens
    case_trace.output_tokens += output_tokens
    case_trace.total_tokens += total_tokens
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": model,
        "gen_ai.conversation.id": case_trace.conversation_id,
        "gen_ai.usage.input_tokens": input_tokens,
        "gen_ai.usage.output_tokens": output_tokens,
        "gen_ai.usage.total_tokens": total_tokens,
        "invoiceguard.tool_calls_requested": tool_calls_emitted,
        "invoiceguard.mode": mode,
        "invoiceguard.release": case_trace.release,
    }
    if provider_name:
        attrs["gen_ai.provider.name"] = provider_name
    case_trace.spans.append(
        RecordedSpan(
            span_id=uuid.uuid4().hex[:16],
            parent_span_id=case_trace.root_span_id,
            op=OP.GEN_AI_CHAT,
            name=f"chat {model}",
            start_ms=start_ms,
            end_ms=end_ms,
            duration_ms=max(0.0, end_ms - start_ms),
            status="ok",
            attributes=attrs,
        )
    )
