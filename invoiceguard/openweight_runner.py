"""Open-weight Colab L4 runner for InvoiceGuard using Qwen2.5-VL-7B-Instruct.

Runs ``REPRESENTATIVE_6_SCANS`` through the exact same ``inspect_scan_quality`` +
``deskew_and_crop_region`` + ``cross_foot_verify`` + ``submit_audit_verdict`` +
sealed ``invoiceguard.verify`` oracle pipeline as ``hybrid_v2``, emitting manual
Sentry SDK 3.1.0 spans under ``release="invoiceguard@2.0.0-openweight-l4"``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

from .agent import HYBRID_V2_SYSTEM_PROMPT
from .tracing import (
    RELEASE_OPENWEIGHT_L4,
    CaseTrace,
    TraceRecorder,
    init_sentry,
    trace_agent_invocation,
    trace_chat_span,
    trace_tool_execution,
    trace_verification_oracle,
)

DEFAULT_OPENWEIGHT_MODEL = "Qwen/Qwen2.5-VL-7B-Instruct"
PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def _resolve_sentry_dsn() -> str:
    """Resolve SENTRY_DSN from Colab userdata or environment without logging it."""
    try:
        from google.colab import userdata  # type: ignore[import-not-found]

        val = userdata.get("SENTRY_DSN")
        if val:
            return str(val).strip()
    except Exception:
        pass
    return os.environ.get("SENTRY_DSN", "").strip()


class VLModelBackend(Protocol):
    mode: str

    def generate(
        self,
        *,
        messages: list[dict[str, Any]],
        max_new_tokens: int = 512,
    ) -> tuple[str, int, int]: ...


class Qwen25VLBackend:
    """Lazy-loading HuggingFace backend for ``Qwen/Qwen2.5-VL-7B-Instruct`` on L4 GPU."""

    mode = "live"

    def __init__(self, model_id: str = DEFAULT_OPENWEIGHT_MODEL) -> None:
        import torch  # type: ignore[import-not-found]
        from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration  # type: ignore[import-not-found]

        self.model_id = model_id
        self.torch = torch
        self.processor = AutoProcessor.from_pretrained(model_id)
        self.model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
            model_id,
            torch_dtype=torch.bfloat16,
            device_map="auto",
        )
        self.model.eval()

    def generate(
        self,
        *,
        messages: list[dict[str, Any]],
        max_new_tokens: int = 512,
    ) -> tuple[str, int, int]:
        from qwen_vl_utils import process_vision_info  # type: ignore[import-not-found]

        text = self.processor.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        image_inputs, video_inputs = process_vision_info(messages)
        inputs = self.processor(
            text=[text],
            images=image_inputs,
            videos=video_inputs,
            padding=True,
            return_tensors="pt",
        ).to(self.model.device)
        in_tokens = int(inputs.input_ids.shape[-1])
        with self.torch.no_grad():
            generated = self.model.generate(**inputs, max_new_tokens=max_new_tokens, do_sample=False)
        trimmed = generated[0][in_tokens:]
        out_tokens = int(trimmed.shape[-1])
        decoded = self.processor.decode(trimmed, skip_special_tokens=True)
        return decoded, in_tokens, out_tokens


def _extract_json_block(text: str) -> dict[str, Any]:
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL)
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
    return {}


def run_openweight_scan(
    scan_id: str,
    backend: VLModelBackend,
    recorder: TraceRecorder,
    *,
    model_id: str = DEFAULT_OPENWEIGHT_MODEL,
    scans_dir: Path | None = None,
) -> CaseTrace:
    """Run one scanned PNG through deskew + Qwen2.5-VL extraction + cross_foot + oracle."""
    from .scan_renderer import get_scan_public_meta, verify_against_oracle
    from .vision_tools import (
        SchemaValidationError,
        dispatch_vision_tool,
    )

    meta = get_scan_public_meta(scan_id, scans_dir=scans_dir)
    conversation_id = f"invoiceguard-openweight-l4-{scan_id}-{uuid.uuid4().hex[:8]}"
    case_trace = CaseTrace(
        case_id=scan_id,
        conversation_id=conversation_id,
        version="openweight_l4",
        release=RELEASE_OPENWEIGHT_L4,
        model=model_id,
        expected_verdict="PENDING_ORACLE",
        expected_error_codes=[],
        expected_discrepancies=0,
        dpi=meta.get("dpi"),
    )

    with trace_agent_invocation(
        agent_name="invoiceguard-openweight-l4",
        model=model_id,
        conversation_id=conversation_id,
        case_trace=case_trace,
        release=RELEASE_OPENWEIGHT_L4,
    ):
        with trace_tool_execution(
            tool_name="inspect_scan_quality",
            tool_input={"scan_id": scan_id},
            case_trace=case_trace,
        ) as holder:
            qual = dispatch_vision_tool("inspect_scan_quality", {"scan_id": scan_id})
            holder["output"] = qual

        angle = float(qual.get("recommended_rotation_deg", qual.get("skew_deg", 0.0)) or 0.0)
        with trace_tool_execution(
            tool_name="deskew_and_crop_region",
            tool_input={"scan_id": scan_id, "angle_deg": angle, "region": "full_deskewed"},
            case_trace=case_trace,
        ) as holder:
            crop = dispatch_vision_tool(
                "deskew_and_crop_region",
                {"scan_id": scan_id, "angle_deg": angle, "region": "full_deskewed"},
            )
            holder["output"] = crop

        prompt = (
            "Extract invoice line items and totals from this deskewed invoice PNG as STRICT JSON ONLY:\n"
            '{"rows":[{"description":"...","qty":1,"unit_price":"$10.00","line_total":"$10.00","unreadable":false}],'
            '"stated_subtotal":"$10.00","stated_tax":"$0.00","stated_total":"$10.00","currency_locale":"auto"}\n'
            "If any cell is smudged, 'N/A', or unreadable, set unreadable=true. Do not compute math mentally."
        )
        messages = [
            {"role": "system", "content": HYBRID_V2_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image", "image": f"file://{Path(crop['crop_path']).resolve().as_posix()}"},
                    {"type": "text", "text": prompt},
                ],
            },
        ]

        with trace_chat_span(
            model=model_id,
            provider_name="huggingface_local",
            case_trace=case_trace,
            mode=backend.mode,
        ) as chat:
            raw_text, in_tok, out_tok = backend.generate(messages=messages, max_new_tokens=512)
            chat["input_tokens"] = in_tok
            chat["output_tokens"] = out_tok
            chat["total_tokens"] = in_tok + out_tok
            chat["tool_calls_emitted"] = ["cross_foot_verify"]

        extracted = _extract_json_block(raw_text)
        verify_args = {
            "scan_id": scan_id,
            "rows": extracted.get("rows") or [],
            "stated_subtotal": extracted.get("stated_subtotal", ""),
            "stated_tax": extracted.get("stated_tax", "0.00"),
            "stated_total": extracted.get("stated_total", ""),
            "currency_locale": extracted.get("currency_locale", "auto"),
        }
        with trace_tool_execution(
            tool_name="cross_foot_verify",
            tool_input=verify_args,
            case_trace=case_trace,
            recoverable_errors=(SchemaValidationError,),
        ) as holder:
            verify_out = dispatch_vision_tool("cross_foot_verify", verify_args)
            holder["output"] = verify_out
        verify_out = holder["output"]

        if verify_out.get("status") == "schema_error":
            verdict = "NEEDS_HUMAN_REVIEW"
            needs_hr = True
            codes = ["SCHEMA_EXTRACTION_FAILED"]
            stated_total = str(extracted.get("stated_total", ""))
        else:
            needs_hr = bool(verify_out.get("needs_human_review", False))
            codes = list(verify_out.get("discrepancy_codes") or [])
            verdict = "NEEDS_HUMAN_REVIEW" if needs_hr else ("DISCREPANCIES_FOUND" if codes else "CLEAN")
            stated_total = str(verify_out.get("computed_total", extracted.get("stated_total", "")))

        submit_args = {
            "scan_id": scan_id,
            "verdict": verdict,
            "stated_total": stated_total,
            "needs_human_review": needs_hr,
            "discrepancy_codes": codes,
            "summary": f"Open-weight {model_id} extraction + deterministic cross_foot_verify on {scan_id}.",
        }
        with trace_tool_execution(
            tool_name="submit_audit_verdict",
            tool_input=submit_args,
            case_trace=case_trace,
            recoverable_errors=(SchemaValidationError,),
        ) as holder:
            submitted = dispatch_vision_tool("submit_audit_verdict", submit_args)
            holder["output"] = submitted

        case_trace.verdict = verdict
        case_trace.needs_human_review = needs_hr
        case_trace.discrepancies_found = sorted(set(codes))

        oracle_result = verify_against_oracle(
            scan_id,
            {
                "verdict": verdict,
                "needs_human_review": needs_hr,
                "discrepancy_codes": codes,
                "stated_total": stated_total,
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


def run_openweight_benchmark(
    *,
    scan_ids: list[str] | None = None,
    model_id: str = DEFAULT_OPENWEIGHT_MODEL,
    output_dir: Path | None = None,
    scans_dir: Path | None = None,
    environment: str = "colab-l4",
    backend: VLModelBackend | None = None,
) -> Path:
    """Run ``REPRESENTATIVE_6_SCANS`` on Qwen2.5-VL-7B-Instruct and write JSON trace."""
    from .scan_renderer import REPRESENTATIVE_6_SCANS

    selected = scan_ids if scan_ids else list(REPRESENTATIVE_6_SCANS)
    out_dir = output_dir or (PACKAGE_ROOT / "traces_out")
    if backend is None:
        init_sentry(dsn=_resolve_sentry_dsn(), release=RELEASE_OPENWEIGHT_L4, environment=environment)
        backend = Qwen25VLBackend(model_id=model_id)

    recorder = TraceRecorder(
        version="openweight_l4",
        mode=backend.mode,
        model=model_id,
        release=RELEASE_OPENWEIGHT_L4,
    )
    for sid in selected:
        run_openweight_scan(sid, backend, recorder, model_id=model_id, scans_dir=scans_dir)

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    recorder.save(out_dir / f"trace_openweight_l4_{backend.mode}_{stamp}.json")
    latest = out_dir / "latest_openweight_l4_live.json"
    if backend.mode == "dry-run":
        latest = out_dir / "latest_openweight_l4_dryrun.json"
    return recorder.save(latest)


def main(argv: list[str] | None = None) -> int:
    from .scan_renderer import REPRESENTATIVE_6_SCANS, list_scans

    parser = argparse.ArgumentParser(description="InvoiceGuard open-weight Qwen2.5-VL-7B-Instruct L4 runner")
    parser.add_argument("--scans", default="rep6", help="'rep6', 'all', or comma-separated scan IDs")
    parser.add_argument("--model", default=DEFAULT_OPENWEIGHT_MODEL)
    parser.add_argument("--out-dir", type=Path, default=PACKAGE_ROOT / "traces_out")
    parser.add_argument("--scans-dir", type=Path, default=None)
    parser.add_argument("--environment", default="colab-l4")
    args = parser.parse_args(argv)

    if args.scans.strip().lower() == "rep6":
        selected = list(REPRESENTATIVE_6_SCANS)
    elif args.scans.strip().lower() == "all":
        selected = list_scans(scans_dir=args.scans_dir)
    else:
        selected = [s.strip() for s in args.scans.split(",") if s.strip()]

    out_path = run_openweight_benchmark(
        scan_ids=selected,
        model_id=args.model,
        output_dir=args.out_dir,
        scans_dir=args.scans_dir,
        environment=args.environment,
    )
    data = json.loads(out_path.read_text(encoding="utf-8"))
    print(f"Saved open-weight trace: {out_path}")
    print(json.dumps(data["summary"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
