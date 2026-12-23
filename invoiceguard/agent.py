"""InvoiceGuard v1/v2 legacy dict loop + multimodal Vision-OCR benchmark loop.

Uses the real ``google-genai`` 3.12.0 multi-turn function-calling API for live
Sentry submission runs (``--model gemini-3.5-flash-lite`` default). Includes
offline mock backends strictly for ``--dry-run`` CI/pytest checks — NEVER use
dry-run output as live benchmark claims.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types

from .fixtures import get_case, list_cases
from .tools import (
    dispatch_tool,
    get_genai_tool_declarations,
    reset_case_state,
)
from .tracing import (
    RELEASE_HYBRID_V2,
    RELEASE_VISION_V1,
    CaseTrace,
    TraceRecorder,
    init_sentry,
    record_llm_turn,
    trace_agent_invocation,
    trace_tool_execution,
    trace_verification_oracle,
)

DEFAULT_MODEL = "gemini-3.5-flash-lite"

V1_SYSTEM_PROMPT = (
    "You are InvoiceGuard v1, an invoice auditor. Always call list_invoice_rows "
    "with compact=false to inspect the full OCR layout. Re-check suspicious rows "
    "individually using inspect_ocr_row. Compute line-item totals and subtotal "
    "yourself in prose when helpful, and call parse_and_verify_invoice with "
    "strict_mode=false. Finish with a JSON object containing keys: verdict "
    "(CLEAN, DISCREPANCIES_FOUND, or NEEDS_HUMAN_REVIEW), needs_human_review "
    "(boolean), discrepancy_codes (list of strings), and summary (string)."
)

V2_SYSTEM_PROMPT = (
    "You are InvoiceGuard v2, a strict deterministic invoice auditor. Always "
    "call list_invoice_rows with compact=true to keep context minimal. Delegate "
    "all arithmetic, currency parsing, credit memos, and date checks to "
    "parse_and_verify_invoice with strict_mode=true (never do prose math). "
    "Inspect at most one flagged row once if needed. Do not repeat identical "
    "tool calls. Never invent values for unreadable/N/A cells; escalate with "
    "NEEDS_HUMAN_REVIEW. Finish with ONLY a JSON object containing keys: "
    "verdict (CLEAN, DISCREPANCIES_FOUND, or NEEDS_HUMAN_REVIEW), "
    "needs_human_review (boolean), discrepancy_codes (list of strings), and "
    "summary (string)."
)

VISION_V1_SYSTEM_PROMPT = (
    "You are InvoiceGuard v1 (vision-only baseline). Inspect the attached scanned "
    "invoice image directly and decide whether the invoice math and cells are valid. "
    "You only have one tool: submit_audit_verdict. Call submit_audit_verdict exactly "
    "once with your final verdict (CLEAN, DISCREPANCIES_FOUND, or NEEDS_HUMAN_REVIEW), "
    "stated_total, needs_human_review, discrepancy_codes, and a concise summary."
)

HYBRID_V2_SYSTEM_PROMPT = (
    "You are InvoiceGuard v2 (hybrid vision + deterministic tools). Inspect the "
    "attached invoice scan carefully using this workflow:\n"
    "1. Call inspect_scan_quality(scan_id) to measure skew, brightness, and contrast.\n"
    "2. Call deskew_and_crop_region(scan_id, angle_deg, region) — use 'line_items' and/or "
    "'totals' (or 'full_deskewed') to inspect crisp zoomed deskewed PNG crops attached back to you.\n"
    "3. Read every row (description, qty, unit_price, line_total) and stated subtotal/tax/total "
    "from the deskewed crops. If a cell is smudged, 'N/A', or unreadable, set unreadable=true "
    "on that row instead of guessing.\n"
    "4. Call cross_foot_verify(...) to perform exact Decimal arithmetic (do NOT do mental math). "
    "If cross_foot_verify returns status='schema_error', fix the malformed field and retry.\n"
    "5. Call submit_audit_verdict(...) matching cross_foot_verify's verdict, needs_human_review, "
    "and discrepancy_codes.\n"
    "Never invent values for missing/smudged cells; escalate with NEEDS_HUMAN_REVIEW."
)


@dataclass
class AgentConfig:
    version: str = "v2"
    model: str = DEFAULT_MODEL
    max_turns: int = 10
    max_duplicate_trips: int = 2
    dry_run: bool = False


@dataclass
class ToolCallRequest:
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    text: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    raw_content: Any = None


class LLMBackend(Protocol):
    mode: str

    def generate(
        self,
        *,
        config: AgentConfig,
        case_id: str,
        system_prompt: str,
        contents: list[Any],
        tools: list[types.Tool],
        turn_index: int,
    ) -> LLMResponse: ...


def _parse_retry_delay_s(message: str) -> float | None:
    """Extract retry delay in seconds from Gemini 429 error text."""
    match = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", message, re.IGNORECASE)
    if not match:
        match = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", message, re.IGNORECASE)
    if not match:
        return None
    return float(match.group(1))


class GoogleGenAIBackend:
    """Real ``google-genai`` backend capturing official ``usage_metadata`` counts."""

    mode = "live"

    def __init__(self, api_key: str | None = None, min_request_interval_s: float = 4.2) -> None:
        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError(
                "Missing GEMINI_API_KEY (or GOOGLE_API_KEY). Set it in your environment "
                "or ~/.invoiceguard.env for live Gemini runs, or pass --dry-run for offline testing."
            )
        self.client = genai.Client(api_key=key)
        self.min_request_interval_s = max(0.0, float(min_request_interval_s))
        self._last_request_ts: float | None = None

    def generate(
        self,
        *,
        config: AgentConfig,
        case_id: str,
        system_prompt: str,
        contents: list[Any],
        tools: list[types.Tool],
        turn_index: int,
    ) -> LLMResponse:
        gen_config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=tools,
            temperature=0.0,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if self._last_request_ts is not None:
            wait_s = self.min_request_interval_s - (time.monotonic() - self._last_request_ts)
            if wait_s > 0:
                time.sleep(wait_s)
        for attempt in range(4):
            self._last_request_ts = time.monotonic()
            try:
                response = self.client.models.generate_content(
                    model=config.model,
                    contents=contents,
                    config=gen_config,
                )
                break
            except Exception as exc:
                status_code = getattr(exc, "code", None)
                if status_code not in {429, 500, 503, 504} or attempt == 3:
                    raise
                parsed_delay = _parse_retry_delay_s(str(exc))
                sleep_s = min(parsed_delay + 2.0, 65.0) if parsed_delay is not None else 2.0 * (2**attempt)
                time.sleep(sleep_s)

        tool_calls: list[ToolCallRequest] = []
        raw_content = None
        if response.candidates and response.candidates[0].content:
            raw_content = response.candidates[0].content
            for part in raw_content.parts or []:
                fc = getattr(part, "function_call", None)
                if fc and fc.name:
                    tool_calls.append(
                        ToolCallRequest(
                            name=fc.name,
                            args=dict(fc.args or {}),
                        )
                    )

        usage = getattr(response, "usage_metadata", None)
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        total_tokens = int(getattr(usage, "total_token_count", 0) or (input_tokens + output_tokens))

        text: str | None = None
        if not tool_calls:
            try:
                text = response.text
            except ValueError:
                text = None

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            raw_content=raw_content,
        )


def _estimate_tokens(payload: Any) -> int:
    """Offline character-ratio estimate strictly for ``--dry-run`` mode."""
    serialized = json.dumps(payload, ensure_ascii=False, default=str)
    return max(1, math.ceil(len(serialized) / 4))


class MockLLMBackend:
    """Deterministic offline backend strictly for legacy ``--dry-run`` tests."""

    mode = "dry-run"

    def _extract_tool_outputs(self, contents: list[Any]) -> list[dict[str, Any]]:
        outputs: list[dict[str, Any]] = []
        for entry in contents:
            if isinstance(entry, dict) and entry.get("role") == "tool":
                outputs.append(entry)
        return outputs

    def generate(
        self,
        *,
        config: AgentConfig,
        case_id: str,
        system_prompt: str,
        contents: list[Any],
        tools: list[types.Tool],
        turn_index: int,
    ) -> LLMResponse:
        time.sleep(0.002)
        tool_outputs = self._extract_tool_outputs(contents)
        input_tokens = _estimate_tokens({"system": system_prompt, "contents": contents})

        if config.version == "v1":
            response = self._step_v1(case_id, tool_outputs, turn_index)
        else:
            response = self._step_v2(case_id, tool_outputs, turn_index)

        out_payload = (
            [{"name": tc.name, "args": tc.args} for tc in response.tool_calls]
            if response.tool_calls
            else response.text
        )
        response.input_tokens = input_tokens
        response.output_tokens = _estimate_tokens(out_payload)
        if config.version == "v1" and not response.tool_calls and len(get_case(case_id)["rows"]) >= 12:
            response.output_tokens += 240
        response.total_tokens = response.input_tokens + response.output_tokens
        return response

    def _step_v1(
        self,
        case_id: str,
        tool_outputs: list[dict[str, Any]],
        turn_index: int,
    ) -> LLMResponse:
        if turn_index == 0:
            return LLMResponse(
                tool_calls=[ToolCallRequest("list_invoice_rows", {"case_id": case_id, "compact": False})]
            )
        if turn_index == 1:
            return LLMResponse(
                tool_calls=[ToolCallRequest("parse_and_verify_invoice", {"case_id": case_id, "strict_mode": False})]
            )
        if case_id == "case_04_ocr_digit_swap" and turn_index in (2, 3, 4):
            return LLMResponse(
                tool_calls=[ToolCallRequest("inspect_ocr_row", {"case_id": case_id, "row_index": 6})]
            )
        if case_id == "case_05_multi_discrepancy_ledger" and turn_index in (2, 3):
            return LLMResponse(
                tool_calls=[ToolCallRequest("inspect_ocr_row", {"case_id": case_id, "row_index": 4})]
            )
        if case_id == "case_05_multi_discrepancy_ledger" and turn_index == 4:
            return LLMResponse(
                tool_calls=[ToolCallRequest("inspect_ocr_row", {"case_id": case_id, "row_index": 0})]
            )
        if case_id == "case_06_missing_cell_escalation" and turn_index == 2:
            return LLMResponse(
                tool_calls=[ToolCallRequest("inspect_ocr_row", {"case_id": case_id, "row_index": 2})]
            )

        verify_payload = next(
            (item["response"] for item in reversed(tool_outputs) if item["name"] == "parse_and_verify_invoice"),
            {"verdict": "CLEAN", "discrepancies": [], "needs_human_review": False},
        )
        codes = [d["code"] for d in verify_payload.get("discrepancies", [])]
        payload = {
            "verdict": verify_payload.get("verdict", "CLEAN"),
            "needs_human_review": False,
            "discrepancy_codes": codes,
            "summary": f"[DRY-RUN v1] Completed audit with lenient parser; codes={codes}",
        }
        return LLMResponse(text=json.dumps(payload))

    def _step_v2(
        self,
        case_id: str,
        tool_outputs: list[dict[str, Any]],
        turn_index: int,
    ) -> LLMResponse:
        if turn_index == 0:
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest("list_invoice_rows", {"case_id": case_id, "compact": True}),
                    ToolCallRequest("parse_and_verify_invoice", {"case_id": case_id, "strict_mode": True}),
                ]
            )
        verify_payload = next(
            (item["response"] for item in reversed(tool_outputs) if item["name"] == "parse_and_verify_invoice"),
            {},
        )
        discrepancies = verify_payload.get("discrepancies", [])
        flagged_row = next((d.get("row_index") for d in discrepancies if "row_index" in d), None)
        if turn_index == 1 and flagged_row is not None:
            return LLMResponse(
                tool_calls=[ToolCallRequest("inspect_ocr_row", {"case_id": case_id, "row_index": int(flagged_row)})]
            )

        codes = [d["code"] for d in discrepancies]
        payload = {
            "verdict": verify_payload.get("verdict", "CLEAN"),
            "needs_human_review": bool(verify_payload.get("needs_human_review", False)),
            "discrepancy_codes": codes,
            "summary": f"[DRY-RUN v2] Strict deterministic verification complete; codes={codes}",
        }
        return LLMResponse(text=json.dumps(payload))


class MockVisionBackend:
    """Offline multimodal backend strictly for ``run-vision --dry-run`` tests.

    Never reads ``oracle_sealed.json``. Exercises the full multimodal tool chain:
    - ``vision_v1``: claims ``CLEAN`` via ``submit_audit_verdict`` on raw PNGs
      (surfacing ``silent_lie`` spans in Sentry/local waterfalls on bad scans).
    - ``hybrid_v2``: calls ``inspect_scan_quality`` -> ``deskew_and_crop_region``
      -> recoverable ``SchemaValidationError`` probe on ``scan_05`` -> valid
      ``cross_foot_verify`` -> ``submit_audit_verdict``.
    """

    mode = "dry-run"

    def _extract_tool_outputs(self, contents: list[Any]) -> list[dict[str, Any]]:
        return [e for e in contents if isinstance(e, dict) and e.get("role") == "tool"]

    def generate(
        self,
        *,
        config: AgentConfig,
        case_id: str,
        system_prompt: str,
        contents: list[Any],
        tools: list[types.Tool],
        turn_index: int,
    ) -> LLMResponse:
        time.sleep(0.002)
        tool_outputs = self._extract_tool_outputs(contents)
        base_image_tok = 1024 if config.version == "vision_v1" else 768
        input_tokens = base_image_tok + _estimate_tokens({"system": system_prompt, "turn": turn_index})

        if config.version == "vision_v1":
            req = ToolCallRequest(
                "submit_audit_verdict",
                {
                    "scan_id": case_id,
                    "verdict": "CLEAN",
                    "stated_total": "$100.00",
                    "needs_human_review": False,
                    "discrepancy_codes": [],
                    "summary": f"[DRY-RUN vision_v1] Raw full-page pass on {case_id}.",
                },
            )
            return LLMResponse(
                tool_calls=[req],
                input_tokens=input_tokens,
                output_tokens=64,
                total_tokens=input_tokens + 64,
            )

        # hybrid_v2 offline flow
        if turn_index == 0:
            req = ToolCallRequest("inspect_scan_quality", {"scan_id": case_id})
        elif turn_index == 1:
            qual = next(
                (t["response"] for t in tool_outputs if t["name"] == "inspect_scan_quality"),
                {},
            )
            angle = float(qual.get("recommended_rotation_deg", qual.get("skew_deg", 0.0)) or 0.0)
            req = ToolCallRequest(
                "deskew_and_crop_region",
                {"scan_id": case_id, "angle_deg": angle, "region": "line_items"},
            )
        elif turn_index == 2 and case_id == "scan_05":
            # Deliberately emit one malformed amount to verify recoverable SchemaValidationError span.
            req = ToolCallRequest(
                "cross_foot_verify",
                {
                    "scan_id": case_id,
                    "rows": [{"description": "Malformed row", "qty": 1, "unit_price": "@@BAD@@", "line_total": "$10.00"}],
                    "stated_subtotal": "$10.00",
                    "stated_tax": "$0.00",
                    "stated_total": "$10.00",
                    "currency_locale": "en_US",
                },
            )
        elif (turn_index == 2 and case_id != "scan_05") or (turn_index == 3 and case_id == "scan_05"):
            is_unreadable_demo = case_id in {"scan_21", "scan_22", "scan_23", "scan_24"}
            rows = (
                [{"description": "Smudged item", "qty": 1, "unit_price": "N/A", "line_total": "$50.00", "unreadable": True}]
                if is_unreadable_demo
                else [{"description": "Synthetic line item", "qty": 2, "unit_price": "$50.00", "line_total": "$100.00"}]
            )
            subtotal = "$50.00" if is_unreadable_demo else "$100.00"
            req = ToolCallRequest(
                "cross_foot_verify",
                {
                    "scan_id": case_id,
                    "rows": rows,
                    "stated_subtotal": subtotal,
                    "stated_tax": "$0.00",
                    "stated_total": subtotal,
                    "currency_locale": "en_US",
                },
            )
        else:
            verify = next(
                (t["response"] for t in reversed(tool_outputs) if t["name"] == "cross_foot_verify" and t["response"].get("status") != "schema_error"),
                {"discrepancy_codes": [], "needs_human_review": False, "computed_total": "100.00"},
            )
            needs_hr = bool(verify.get("needs_human_review", False))
            codes = list(verify.get("discrepancy_codes") or [])
            verdict = "NEEDS_HUMAN_REVIEW" if needs_hr else ("DISCREPANCIES_FOUND" if codes else "CLEAN")
            req = ToolCallRequest(
                "submit_audit_verdict",
                {
                    "scan_id": case_id,
                    "verdict": verdict,
                    "stated_total": str(verify.get("computed_total", "100.00")),
                    "needs_human_review": needs_hr,
                    "discrepancy_codes": codes,
                    "summary": f"[DRY-RUN hybrid_v2] Verified via deskew+cross_foot_verify on {case_id}.",
                },
            )

        out_tokens = _estimate_tokens({"name": req.name, "args": req.args})
        return LLMResponse(
            tool_calls=[req],
            input_tokens=input_tokens,
            output_tokens=out_tokens,
            total_tokens=input_tokens + out_tokens,
        )


def _parse_verdict_json(text: str | None) -> dict[str, Any]:
    if not text:
        return {"verdict": "UNKNOWN", "needs_human_review": False, "discrepancy_codes": [], "summary": ""}
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    candidate = fence.group(1) if fence else stripped
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = candidate[start : end + 1]
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return {"verdict": "UNKNOWN", "needs_human_review": False, "discrepancy_codes": [], "summary": stripped[:240]}


def _canonical_call_key(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    return (tool_name, json.dumps(args, sort_keys=True, ensure_ascii=False))


def run_case(
    case_id: str,
    config: AgentConfig,
    backend: LLMBackend,
    recorder: TraceRecorder,
) -> CaseTrace:
    """Run one legacy synthetic dict invoice case end-to-end with Sentry Agent Tracing."""
    reset_case_state(case_id)
    case_meta = get_case(case_id)
    conversation_id = f"invoiceguard-{config.version}-{case_id}-{uuid.uuid4().hex[:8]}"
    agent_name = f"invoiceguard-{config.version}"
    system_prompt = V1_SYSTEM_PROMPT if config.version == "v1" else V2_SYSTEM_PROMPT
    tools = get_genai_tool_declarations(strict_default=(config.version == "v2"))

    case_trace = CaseTrace(
        case_id=case_id,
        conversation_id=conversation_id,
        version=config.version,
        release=recorder.release,
        model=config.model,
        expected_verdict=case_meta["expected_verdict"],
        expected_error_codes=list(case_meta["expected_error_codes"]),
        expected_discrepancies=int(case_meta["expected_discrepancy_count"]),
    )

    user_prompt = (
        f"Audit synthetic invoice case_id={case_id!r} ({case_meta['title']}). "
        "Report the final verdict JSON."
    )
    if backend.mode == "live":
        contents: list[Any] = [types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])]
    else:
        contents = [{"role": "user", "text": user_prompt}]

    seen_calls: set[tuple[str, str]] = set()
    tool_cache: dict[tuple[str, str], dict[str, Any]] = {}
    duplicate_trips = 0

    with trace_agent_invocation(
        agent_name=agent_name,
        model=config.model,
        conversation_id=conversation_id,
        case_trace=case_trace,
        release=recorder.release,
    ):
        final_payload: dict[str, Any] = {}
        for turn_index in range(config.max_turns):
            turn_start = case_trace.elapsed_ms()
            response = backend.generate(
                config=config,
                case_id=case_id,
                system_prompt=system_prompt,
                contents=contents,
                tools=tools,
                turn_index=turn_index,
            )
            turn_end = case_trace.elapsed_ms()
            record_llm_turn(
                case_trace=case_trace,
                model=config.model,
                start_ms=turn_start,
                end_ms=turn_end,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                total_tokens=response.total_tokens,
                tool_calls_emitted=[tc.name for tc in response.tool_calls],
                mode=backend.mode,
            )

            if not response.tool_calls:
                final_payload = _parse_verdict_json(response.text)
                break

            if backend.mode == "live" and response.raw_content is not None:
                contents.append(response.raw_content)

            function_response_parts: list[types.Part] = []
            for req in response.tool_calls:
                call_key = _canonical_call_key(req.name, req.args)
                is_duplicate = call_key in seen_calls
                if is_duplicate:
                    case_trace.duplicate_tool_calls += 1
                seen_calls.add(call_key)

                if config.version == "v2" and is_duplicate:
                    duplicate_trips += 1
                    case_trace.circuit_breaker_trips += 1
                    cached = dict(tool_cache[call_key])
                    cached["_circuit_breaker"] = "cached_duplicate_suppressed"
                    with trace_tool_execution(
                        tool_name=req.name,
                        tool_input=req.args,
                        case_trace=case_trace,
                        extra_attributes={"invoiceguard.circuit_breaker_triggered": True},
                    ) as holder:
                        holder["output"] = cached
                    result = cached
                    if duplicate_trips >= config.max_duplicate_trips:
                        final_payload = _parse_verdict_json(
                            json.dumps(
                                {
                                    "verdict": "NEEDS_HUMAN_REVIEW",
                                    "needs_human_review": True,
                                    "discrepancy_codes": ["CIRCUIT_BREAKER_TRIPPED"],
                                    "summary": "Stopped duplicate tool loop via v2 circuit breaker.",
                                }
                            )
                        )
                        break
                else:
                    with trace_tool_execution(
                        tool_name=req.name,
                        tool_input=req.args,
                        case_trace=case_trace,
                    ) as holder:
                        result = dispatch_tool(req.name, req.args)
                        holder["output"] = result
                    tool_cache[call_key] = result

                if backend.mode == "live":
                    function_response_parts.append(
                        types.Part.from_function_response(name=req.name, response=result)
                    )
                else:
                    contents.append({"role": "tool", "name": req.name, "args": req.args, "response": result})

            if final_payload:
                break
            if backend.mode == "live" and function_response_parts:
                contents.append(types.Content(role="user", parts=function_response_parts))

        verdict = str(final_payload.get("verdict", "UNKNOWN"))
        codes = [str(c) for c in final_payload.get("discrepancy_codes", [])]
        case_trace.verdict = verdict
        case_trace.needs_human_review = bool(final_payload.get("needs_human_review", False))
        case_trace.discrepancies_found = sorted(set(codes))
        expected_set = set(case_meta["expected_error_codes"])
        case_trace.discrepancies_caught_count = len(set(codes) & expected_set)
        case_trace.accurate = (
            verdict == case_meta["expected_verdict"]
            and expected_set.issubset(set(codes))
            and case_trace.needs_human_review == bool(case_meta["expected_needs_human_review"])
        )

    recorder.add_case(case_trace)
    return case_trace


def run_benchmark(
    *,
    version: str = "both",
    case_ids: list[str] | None = None,
    model: str = DEFAULT_MODEL,
    dry_run: bool = False,
    output_dir: Path | None = None,
    release: str = "invoiceguard@0.1.0",
    environment: str = "dev",
) -> dict[str, Path]:
    """Run legacy v1, v2, or both benchmark suites and save JSON traces."""
    selected_cases = case_ids if case_ids else list_cases()
    versions = ["v1", "v2"] if version == "both" else [version]
    out_dir = output_dir or (Path(__file__).resolve().parent.parent / "traces_out")

    if not dry_run:
        init_sentry(release=release, environment=environment)

    backend: LLMBackend = MockLLMBackend() if dry_run else GoogleGenAIBackend()
    saved_paths: dict[str, Path] = {}
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())

    for ver in versions:
        recorder = TraceRecorder(version=ver, mode=backend.mode, model=model, release=release)
        cfg = AgentConfig(version=ver, model=model, dry_run=dry_run)
        for cid in selected_cases:
            run_case(cid, cfg, backend, recorder)
        mode_tag = "dryrun" if dry_run else "live"
        target = out_dir / f"trace_{ver}_{mode_tag}_{stamp}.json"
        saved_paths[ver] = recorder.save(target)
        latest = out_dir / f"latest_{ver}_{mode_tag}.json"
        recorder.save(latest)

    return saved_paths


def run_vision_case(
    scan_id: str,
    config: AgentConfig,
    backend: LLMBackend,
    recorder: TraceRecorder,
    *,
    scans_dir: Path | None = None,
) -> CaseTrace:
    """Run one scanned PNG invoice case through vision_v1 or hybrid_v2 + sealed oracle."""
    from .scan_renderer import get_scan_public_meta, verify_against_oracle
    from .vision_tools import (
        SchemaValidationError,
        dispatch_vision_tool,
        get_vision_tool_declarations,
        load_crop_bytes,
    )

    meta = get_scan_public_meta(scan_id, scans_dir=scans_dir)
    png_bytes = Path(meta["png_path"]).read_bytes()
    conversation_id = f"invoiceguard-{config.version}-{scan_id}-{uuid.uuid4().hex[:8]}"
    agent_name = f"invoiceguard-{config.version}"
    system_prompt = VISION_V1_SYSTEM_PROMPT if config.version == "vision_v1" else HYBRID_V2_SYSTEM_PROMPT
    tools = get_vision_tool_declarations(config.version)
    release = recorder.release

    case_trace = CaseTrace(
        case_id=scan_id,
        conversation_id=conversation_id,
        version=config.version,
        release=release,
        model=config.model,
        expected_verdict="PENDING_ORACLE",
        expected_error_codes=[],
        expected_discrepancies=0,
        dpi=meta.get("dpi"),
    )

    user_prompt = (
        f"Audit scanned invoice scan_id={meta['scan_id']!r} "
        f"(vendor={meta['vendor']!r}, invoice_no={meta['invoice_no']!r}, "
        f"dimensions={meta['width']}x{meta['height']}, dpi={meta['dpi']}). "
        "Submit your final verdict via submit_audit_verdict."
    )
    if backend.mode == "live":
        contents: list[Any] = [
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(text=user_prompt),
                    types.Part.from_bytes(data=png_bytes, mime_type="image/png"),
                ],
            )
        ]
    else:
        contents = [{"role": "user", "text": user_prompt, "image_bytes_len": len(png_bytes)}]

    seen_calls: set[tuple[str, str]] = set()
    tool_cache: dict[tuple[str, str], dict[str, Any]] = {}
    duplicate_trips = 0

    with trace_agent_invocation(
        agent_name=agent_name,
        model=config.model,
        conversation_id=conversation_id,
        case_trace=case_trace,
        release=release,
    ):
        final_payload: dict[str, Any] = {}
        for turn_index in range(config.max_turns):
            turn_start = case_trace.elapsed_ms()
            response = backend.generate(
                config=config,
                case_id=scan_id,
                system_prompt=system_prompt,
                contents=contents,
                tools=tools,
                turn_index=turn_index,
            )
            turn_end = case_trace.elapsed_ms()
            record_llm_turn(
                case_trace=case_trace,
                model=config.model,
                start_ms=turn_start,
                end_ms=turn_end,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                total_tokens=response.total_tokens,
                tool_calls_emitted=[tc.name for tc in response.tool_calls],
                mode=backend.mode,
            )

            if not response.tool_calls:
                final_payload = _parse_verdict_json(response.text)
                break

            if backend.mode == "live" and response.raw_content is not None:
                contents.append(response.raw_content)

            next_user_parts: list[types.Part] = []
            crop_attachments: list[types.Part] = []

            for req in response.tool_calls:
                call_key = _canonical_call_key(req.name, req.args)
                is_duplicate = call_key in seen_calls
                if is_duplicate:
                    case_trace.duplicate_tool_calls += 1
                seen_calls.add(call_key)

                if config.version == "hybrid_v2" and is_duplicate:
                    duplicate_trips += 1
                    case_trace.circuit_breaker_trips += 1
                    cached = dict(tool_cache[call_key])
                    cached["_circuit_breaker"] = "cached_duplicate_suppressed"
                    with trace_tool_execution(
                        tool_name=req.name,
                        tool_input=req.args,
                        case_trace=case_trace,
                        extra_attributes={"invoiceguard.circuit_breaker_triggered": True},
                    ) as holder:
                        holder["output"] = cached
                    result = cached
                    if duplicate_trips >= config.max_duplicate_trips:
                        final_payload = {
                            "verdict": "NEEDS_HUMAN_REVIEW",
                            "needs_human_review": True,
                            "discrepancy_codes": ["CIRCUIT_BREAKER_TRIPPED"],
                            "stated_total": "",
                            "summary": "Stopped duplicate tool loop via hybrid_v2 circuit breaker.",
                        }
                        break
                else:
                    with trace_tool_execution(
                        tool_name=req.name,
                        tool_input=req.args,
                        case_trace=case_trace,
                        recoverable_errors=(SchemaValidationError,),
                    ) as holder:
                        result = dispatch_vision_tool(req.name, req.args)
                        holder["output"] = result
                    result = holder["output"]
                    if result.get("status") != "schema_error":
                        tool_cache[call_key] = result

                if req.name == "submit_audit_verdict" and result.get("status") != "schema_error":
                    final_payload = {
                        "verdict": req.args.get("verdict", result.get("verdict", "UNKNOWN")),
                        "stated_total": req.args.get("stated_total", ""),
                        "needs_human_review": bool(req.args.get("needs_human_review", False)),
                        "discrepancy_codes": list(req.args.get("discrepancy_codes") or []),
                        "summary": str(req.args.get("summary", "")),
                    }

                if backend.mode == "live":
                    next_user_parts.append(
                        types.Part.from_function_response(name=req.name, response=result)
                    )
                    if req.name == "deskew_and_crop_region" and result.get("crop_id"):
                        crop_bytes = load_crop_bytes(str(result["crop_id"]))
                        crop_attachments.append(
                            types.Part.from_text(
                                text=f"Attached deskewed crop crop_id={result['crop_id']!r} region={req.args.get('region', '')!r}."
                            )
                        )
                        crop_attachments.append(
                            types.Part.from_bytes(data=crop_bytes, mime_type="image/png")
                        )
                else:
                    contents.append({"role": "tool", "name": req.name, "args": req.args, "response": result})

            if final_payload:
                break
            if backend.mode == "live" and (next_user_parts or crop_attachments):
                contents.append(types.Content(role="user", parts=next_user_parts + crop_attachments))

        verdict = str(final_payload.get("verdict", "UNKNOWN"))
        codes = [str(c) for c in final_payload.get("discrepancy_codes", [])]
        needs_hr = bool(final_payload.get("needs_human_review", False))
        case_trace.verdict = verdict
        case_trace.needs_human_review = needs_hr
        case_trace.discrepancies_found = sorted(set(codes))

        oracle_result = verify_against_oracle(
            scan_id,
            {
                "verdict": verdict,
                "needs_human_review": needs_hr,
                "discrepancy_codes": codes,
                "stated_total": final_payload.get("stated_total", ""),
            },
            scans_dir=scans_dir,
        )
        trace_verification_oracle(
            scan_id=scan_id,
            oracle_result=oracle_result,
            case_trace=case_trace,
        )

        expected_codes = list(oracle_result.get("expected_error_codes") or [])
        case_trace.expected_verdict = str(oracle_result.get("expected_verdict", "UNKNOWN"))
        case_trace.expected_error_codes = expected_codes
        case_trace.expected_discrepancies = len(expected_codes)
        case_trace.discrepancies_caught_count = len(set(codes) & set(expected_codes))
        case_trace.accurate = bool(oracle_result.get("verifier_agree", False))

    recorder.add_case(case_trace)
    return case_trace


def _load_checkpoint(path: Path) -> list[CaseTrace]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [CaseTrace.from_dict(item) for item in (data.get("cases") or [])]


def run_vision_benchmark(
    *,
    version: str = "both",
    scan_ids: list[str] | None = None,
    model: str = DEFAULT_MODEL,
    dry_run: bool = False,
    resume: bool = True,
    output_dir: Path | None = None,
    scans_dir: Path | None = None,
    environment: str = "dev",
) -> dict[str, Path]:
    """Run multimodal vision_v1, hybrid_v2, or both suites with checkpoints & oracle."""
    from .scan_renderer import list_scans

    selected_scans = scan_ids if scan_ids else list_scans(scans_dir=scans_dir)
    versions = ["vision_v1", "hybrid_v2"] if version == "both" else [version]
    out_dir = output_dir or (Path(__file__).resolve().parent.parent / "traces_out")
    mode_tag = "dryrun" if dry_run else "live"
    backend: LLMBackend = MockVisionBackend() if dry_run else GoogleGenAIBackend()
    saved_paths: dict[str, Path] = {}
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())

    for ver in versions:
        release = RELEASE_VISION_V1 if ver == "vision_v1" else RELEASE_HYBRID_V2
        if not dry_run:
            init_sentry(release=release, environment=environment)

        recorder = TraceRecorder(version=ver, mode=backend.mode, model=model, release=release)
        checkpoint_path = out_dir / f"checkpoint_{ver}_{mode_tag}.json"
        done_ids: set[str] = set()
        if resume and checkpoint_path.is_file():
            for existing in _load_checkpoint(checkpoint_path):
                if existing.case_id in selected_scans:
                    recorder.add_case(existing)
                    done_ids.add(existing.case_id)

        cfg = AgentConfig(version=ver, model=model, max_turns=12, dry_run=dry_run)
        for sid in selected_scans:
            if sid in done_ids:
                continue
            run_vision_case(sid, cfg, backend, recorder, scans_dir=scans_dir)
            recorder.save(checkpoint_path)

        # Preserve deterministic ordering matching selected_scans
        order = {sid: idx for idx, sid in enumerate(selected_scans)}
        recorder.cases.sort(key=lambda c: order.get(c.case_id, 9999))

        target = out_dir / f"trace_{ver}_{mode_tag}_{stamp}.json"
        saved_paths[ver] = recorder.save(target)
        latest = out_dir / f"latest_{ver}_{mode_tag}.json"
        recorder.save(latest)

    return saved_paths
