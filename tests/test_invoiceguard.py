"""Comprehensive tests for InvoiceGuard, Sentry SDK 3.1.0 tracing, CLI, and HTML demo."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import sentry_sdk

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from invoiceguard import agent, cli, fixtures, tools, tracing  # noqa: E402


# --- (a) Fixtures & zero-PII invariants ---


def test_six_fixtures_and_zero_pii_invariants() -> None:
    case_ids = fixtures.list_cases()
    assert case_ids == [
        "case_01_clean_baseline",
        "case_02_eu_decimal_trap",
        "case_03_accounting_parens_credit",
        "case_04_ocr_digit_swap",
        "case_05_multi_discrepancy_ledger",
        "case_06_missing_cell_escalation",
    ]
    assert len(fixtures.get_case("case_04_ocr_digit_swap")["rows"]) == 12
    assert len(fixtures.get_case("case_05_multi_discrepancy_ledger")["rows"]) == 18

    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\b(?:\+?\d{1,3}[-.\s])?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
    ssn_re = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

    for cid in case_ids:
        blob = json.dumps(fixtures.get_case(cid))
        assert not email_re.search(blob), f"Unexpected email-like PII in {cid}"
        assert not phone_re.search(blob), f"Unexpected phone-like PII in {cid}"
        assert not ssn_re.search(blob), f"Unexpected SSN-like PII in {cid}"
        assert "(Synthetic)" in fixtures.get_case(cid)["vendor"]


def test_submission_manifest_exists_without_bom() -> None:
    manifest_path = PACKAGE_ROOT / "submission_manifest.json"
    if not manifest_path.is_file():
        pytest.skip("submission_manifest.json is workspace-only")
    raw = manifest_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "submission_manifest.json must be UTF-8 without BOM"
    data = json.loads(raw.decode("utf-8"))
    assert data["attempt_id"] == "attempt_11_sentry_agent_challenge"
    assert data["channel"] == "writing_challenge"
    assert data["status"] in {"drafted", "submitted_active"}
    assert data["upfront_spend_php"] == 0.0
    assert data["target_reward"] == {"amount": 1000.0, "currency": "USD"}


# --- (b) Bug #1 silent failure vs v2 strict parsing ---


def test_parse_money_formats_and_malformed_error() -> None:
    assert str(tools.parse_money("EUR 1.250,50", "de_DE")) == "1250.50"
    assert str(tools.parse_money("($120.00)", "en_PH")) == "-120.00"
    assert str(tools.parse_money("PHP 2,500.00", "en_PH")) == "2500.00"
    assert str(tools.parse_money("(1.250,50)", "de_DE")) == "-1250.50"
    assert str(tools.parse_money("€45,99", "de_DE")) == "45.99"
    assert str(tools.parse_money("₱850.00", "en_PH")) == "850.00"
    with pytest.raises(tools.InvoiceParseError):
        tools.parse_money("@@CORRUPT@@")
    with pytest.raises(tools.InvoiceParseError):
        tools.parse_money("N/A")


def test_v1_silent_parse_failure_vs_v2_strict_all_cases() -> None:
    tools.reset_case_state()

    # Case 1: clean baseline
    r1 = tools.parse_and_verify_invoice("case_01_clean_baseline", strict_mode=False)
    r2 = tools.parse_and_verify_invoice("case_01_clean_baseline", strict_mode=True)
    assert r1["verdict"] == "CLEAN"
    assert r2["verdict"] == "CLEAN"
    assert r2["discrepancies"] == []

    # Case 2: EU decimal trap — v1 silently returns CLEAN, v2 catches row & subtotal mismatch
    eu_v1 = tools.parse_and_verify_invoice("case_02_eu_decimal_trap", strict_mode=False)
    eu_v2 = tools.parse_and_verify_invoice("case_02_eu_decimal_trap", strict_mode=True)
    assert eu_v1["status"] == "ok" and eu_v1["discrepancies"] == [] and eu_v1["rows_parsed"] == 0
    assert eu_v2["verdict"] == "DISCREPANCIES_FOUND"
    assert {"ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH"}.issubset({d["code"] for d in eu_v2["discrepancies"]})

    # Case 3: accounting parens credit — v1 drops ($120.00) silently, v2 catches subtotal error
    cr_v1 = tools.parse_and_verify_invoice("case_03_accounting_parens_credit", strict_mode=False)
    cr_v2 = tools.parse_and_verify_invoice("case_03_accounting_parens_credit", strict_mode=True)
    assert cr_v1["status"] == "ok" and cr_v1["discrepancies"] == []
    assert cr_v2["verdict"] == "DISCREPANCIES_FOUND"
    assert {d["code"] for d in cr_v2["discrepancies"]} == {"SUBTOTAL_MISMATCH"}

    # Case 4: OCR digit swap ($582 -> $588)
    sw_v2 = tools.parse_and_verify_invoice("case_04_ocr_digit_swap", strict_mode=True)
    assert sw_v2["verdict"] == "DISCREPANCIES_FOUND"
    assert {"ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH"}.issubset({d["code"] for d in sw_v2["discrepancies"]})

    # Case 5: multi-discrepancy ledger (qty/unit, tax, ambiguous date)
    lg_v1 = tools.parse_and_verify_invoice("case_05_multi_discrepancy_ledger", strict_mode=False)
    lg_v2 = tools.parse_and_verify_invoice("case_05_multi_discrepancy_ledger", strict_mode=True)
    v1_codes = {d["code"] for d in lg_v1["discrepancies"]}
    v2_codes = {d["code"] for d in lg_v2["discrepancies"]}
    assert "AMBIGUOUS_DATE_FORMAT" not in v1_codes
    assert {"ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH", "TAX_MISMATCH", "AMBIGUOUS_DATE_FORMAT"}.issubset(v2_codes)

    # Case 6: missing "N/A" cell -> v1 stays CLEAN, v2 escalates NEEDS_HUMAN_REVIEW
    na_v1 = tools.parse_and_verify_invoice("case_06_missing_cell_escalation", strict_mode=False)
    na_v2 = tools.parse_and_verify_invoice("case_06_missing_cell_escalation", strict_mode=True)
    assert na_v1["verdict"] == "CLEAN" and na_v1["needs_human_review"] is False
    assert na_v2["verdict"] == "NEEDS_HUMAN_REVIEW"
    assert na_v2["needs_human_review"] is True
    assert {d["code"] for d in na_v2["discrepancies"]} == {"MISSING_OR_UNREADABLE_CELL"}


def test_strict_mode_raises_invoice_parse_error_on_malformed_input() -> None:
    tools.reset_case_state("case_01_clean_baseline")
    tools.inject_malformed_value("case_01_clean_baseline", 0, "unit_price", "@@CORRUPT_BIN@@")
    with pytest.raises(tools.InvoiceParseError):
        tools.parse_and_verify_invoice("case_01_clean_baseline", strict_mode=True)
    tools.reset_case_state("case_01_clean_baseline")


# --- (c) Compact payload, apply_row_correction, and v2 circuit breaker ---


def test_compact_table_reduces_payload_and_correction_re_verifies() -> None:
    tools.reset_case_state()
    bloated = json.dumps(tools.list_invoice_rows("case_05_multi_discrepancy_ledger", compact=False))
    compact = json.dumps(tools.list_invoice_rows("case_05_multi_discrepancy_ledger", compact=True))
    assert len(compact) < len(bloated) * 0.25

    patch = tools.apply_row_correction(
        case_id="case_02_eu_decimal_trap",
        row_index=0,
        field="line_total",
        new_value="EUR 2.501,00",
        reason="Match 2 * EUR 1.250,50",
    )
    assert patch["status"] == "patched"
    assert patch["verification"]["verdict"] == "CLEAN"
    tools.reset_case_state("case_02_eu_decimal_trap")


class _LoopingDuplicateBackend:
    mode = "dry-run"

    def generate(self, **kwargs: Any) -> agent.LLMResponse:
        return agent.LLMResponse(
            tool_calls=[agent.ToolCallRequest("inspect_ocr_row", {"case_id": kwargs["case_id"], "row_index": 0})],
            input_tokens=50,
            output_tokens=15,
            total_tokens=65,
        )


def test_v2_duplicate_call_circuit_breaker_stops_runaway_loop() -> None:
    recorder = tracing.TraceRecorder(version="v2", mode="dry-run", model="mock")
    cfg = agent.AgentConfig(version="v2", model="mock", max_turns=6, max_duplicate_trips=2, dry_run=True)
    trace = agent.run_case("case_01_clean_baseline", cfg, _LoopingDuplicateBackend(), recorder)
    assert trace.duplicate_tool_calls == 2
    assert trace.circuit_breaker_trips == 2
    assert trace.tool_calls == 3  # 1 fresh + 2 cached duplicate trips -> stopped
    assert trace.verdict == "NEEDS_HUMAN_REVIEW"
    assert "CIRCUIT_BREAKER_TRIPPED" in trace.discrepancies_found


# --- (d) Sentry SDK 3.1.0 span emission & error capture ---


def test_sentry_3x_agent_and_tool_spans_plus_error_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_spans: list[dict[str, Any]] = []
    captured_exceptions: list[BaseException] = []

    def before_send_span(span: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
        captured_spans.append(span)
        return span

    def noop_transport(envelope: Any) -> None:
        return None

    def fake_capture_exception(exc: BaseException) -> None:
        captured_exceptions.append(exc)

    initialized = tracing.init_sentry(
        dsn="https://examplePublicKey@example.invalid/1",
        release="invoiceguard@test",
        environment="pytest",
        before_send_span=before_send_span,
        transport=noop_transport,
    )
    assert initialized is True
    monkeypatch.setattr(sentry_sdk, "capture_exception", fake_capture_exception)

    try:
        tools.reset_case_state("case_01_clean_baseline")
        recorder = tracing.TraceRecorder(version="v2", mode="live", model="gemini-3.5-flash-lite")
        case_trace = tracing.CaseTrace(
            case_id="case_01_clean_baseline",
            conversation_id="conv-test-001",
            version="v2",
            model="gemini-3.5-flash-lite",
            expected_verdict="CLEAN",
            expected_error_codes=[],
            expected_discrepancies=0,
        )

        with tracing.trace_agent_invocation(
            agent_name="invoiceguard-v2",
            model="gemini-3.5-flash-lite",
            conversation_id="conv-test-001",
            case_trace=case_trace,
        ):
            with tracing.trace_tool_execution(
                tool_name="parse_and_verify_invoice",
                tool_input={"case_id": "case_01_clean_baseline", "strict_mode": True},
                case_trace=case_trace,
            ) as holder:
                holder["output"] = tools.parse_and_verify_invoice("case_01_clean_baseline", strict_mode=True)

            tools.inject_malformed_value("case_01_clean_baseline", 0, "unit_price", "CORRUPT_BAD")
            with pytest.raises(tools.InvoiceParseError):
                with tracing.trace_tool_execution(
                    tool_name="parse_and_verify_invoice",
                    tool_input={"case_id": "case_01_clean_baseline", "strict_mode": True},
                    case_trace=case_trace,
                ):
                    tools.parse_and_verify_invoice("case_01_clean_baseline", strict_mode=True)

        sentry_sdk.flush(timeout=2.0)
        recorder.add_case(case_trace)

        agent_spans = [
            s for s in captured_spans
            if s.get("attributes", {}).get("gen_ai.operation.name") == "invoke_agent"
        ]
        tool_spans = [
            s for s in captured_spans
            if s.get("attributes", {}).get("gen_ai.operation.name") == "execute_tool"
        ]
        assert len(agent_spans) == 1
        assert agent_spans[0]["attributes"]["gen_ai.agent.name"] == "invoiceguard-v2"
        assert agent_spans[0]["attributes"]["gen_ai.request.model"] == "gemini-3.5-flash-lite"
        assert agent_spans[0]["attributes"]["gen_ai.conversation.id"] == "conv-test-001"

        assert len(tool_spans) == 2
        ok_span = next(s for s in tool_spans if s.get("status") == "ok")
        err_span = next(s for s in tool_spans if s.get("status") == "error")
        assert ok_span["attributes"]["gen_ai.tool.name"] == "parse_and_verify_invoice"
        assert "gen_ai.tool.input" in ok_span["attributes"]
        assert "gen_ai.tool.output" in ok_span["attributes"]
        assert err_span["attributes"]["error.type"] == "InvoiceParseError"
        assert err_span["attributes"]["sentry.status_detail"] == "internal_error"
        assert len(captured_exceptions) == 1
        assert isinstance(captured_exceptions[0], tools.InvoiceParseError)
        assert case_trace.tool_errors == 1
    finally:
        tools.reset_case_state("case_01_clean_baseline")
        sentry_sdk.get_client().close(timeout=0.5)


# --- (e) Dry-run benchmark + compare Markdown + build-demo HTML ---


def test_dry_run_benchmark_compare_and_build_demo(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "_load_dotenv", lambda _path: None)
    had_env = (PACKAGE_ROOT / ".env").exists()
    traces_dir = tmp_path / "traces_out"
    demo_path = tmp_path / "demo" / "index.html"

    exit_run = cli.main(["run", "--version", "both", "--cases", "all", "--dry-run", "--out-dir", str(traces_dir)])
    assert exit_run == 0
    v1_path = traces_dir / "latest_v1_dryrun.json"
    v2_path = traces_dir / "latest_v2_dryrun.json"
    assert v1_path.is_file() and v2_path.is_file()

    v1_data = json.loads(v1_path.read_text(encoding="utf-8"))
    v2_data = json.loads(v2_path.read_text(encoding="utf-8"))
    assert v1_data["mode"] == "dry-run"
    assert v2_data["mode"] == "dry-run"
    assert v2_data["summary"]["accurate_cases"] == 6
    assert v1_data["summary"]["accurate_cases"] < v2_data["summary"]["accurate_cases"]
    assert v2_data["summary"]["total_tokens"] < v1_data["summary"]["total_tokens"]
    assert v2_data["summary"]["duplicate_tool_calls"] == 0
    assert v1_data["summary"]["duplicate_tool_calls"] > 0

    capsys.readouterr()
    exit_cmp = cli.main(["compare", str(v1_path), str(v2_path)])
    assert exit_cmp == 0
    md = capsys.readouterr().out
    assert "DRY-RUN" in md
    assert "| Metric | v1 (Buggy Baseline) | v2 (Trace-Driven Fix) | Delta |" in md
    assert "case_02_eu_decimal_trap" in md

    exit_demo = cli.main(["build-demo", "--traces-dir", str(traces_dir), "--scans-dir", str(tmp_path / "scans"), "--out", str(demo_path)])
    assert exit_demo == 0
    html_text = demo_path.read_text(encoding="utf-8")
    assert "InvoiceGuard — Sentry SDK 3.x Agent Tracing Viewer" in html_text
    assert "DRY-RUN SAMPLE" in html_text
    assert "case_05_multi_discrepancy_ledger" in html_text
    assert "https://" not in html_text and "http://" not in html_text
    assert (PACKAGE_ROOT / ".env").exists() == had_env


def test_load_dotenv_parses_safely_without_overwriting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "",
                "# comment line",
                "   # indented comment",
                "IG_TEST_PLAIN=alpha_value",
                'IG_TEST_DOUBLE="quoted_double"',
                "IG_TEST_SINGLE='quoted_single'",
                'export IG_TEST_EXPORT="exported_val"',
                "IG_TEST_EQ=left=right",
                "IG_TEST_EXISTING=from_file",
                "MALFORMED_NO_EQUALS",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    keys = ("IG_TEST_PLAIN", "IG_TEST_DOUBLE", "IG_TEST_SINGLE", "IG_TEST_EXPORT", "IG_TEST_EQ")
    for name in keys:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("IG_TEST_EXISTING", "already_set")

    try:
        cli._load_dotenv(env_file)

        assert os.environ["IG_TEST_PLAIN"] == "alpha_value"
        assert os.environ["IG_TEST_DOUBLE"] == "quoted_double"
        assert os.environ["IG_TEST_SINGLE"] == "quoted_single"
        assert os.environ["IG_TEST_EXPORT"] == "exported_val"
        assert os.environ["IG_TEST_EQ"] == "left=right"
        assert os.environ["IG_TEST_EXISTING"] == "already_set"

        # Missing file is a quiet no-op
        cli._load_dotenv(tmp_path / "does_not_exist.env")
    finally:
        for name in keys:
            os.environ.pop(name, None)


def test_parse_retry_delay_s() -> None:
    from invoiceguard.agent import _parse_retry_delay_s

    assert _parse_retry_delay_s("Please retry in 28.353179156s.") == pytest.approx(28.353179156)
    assert _parse_retry_delay_s("{'retryDelay': '28s'}") == pytest.approx(28.0)
    assert _parse_retry_delay_s("transient high demand") is None



# --- (f) Option 1 multimodal Vision-OCR upgrade tests ---


def test_resolve_dotenv_path_lookup_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit_env = tmp_path / "explicit.env"
    explicit_env.write_text("X=1\n", encoding="utf-8")
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    home_env = fake_home / ".invoiceguard.env"
    home_env.write_text("X=2\n", encoding="utf-8")

    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

    # 1. INVOICEGUARD_ENV_FILE wins
    monkeypatch.setenv("INVOICEGUARD_ENV_FILE", str(explicit_env))
    assert cli._resolve_dotenv_path() == explicit_env

    # 2. ~/.invoiceguard.env is next
    monkeypatch.delenv("INVOICEGUARD_ENV_FILE", raising=False)
    assert cli._resolve_dotenv_path() == home_env

    # 3. PACKAGE_ROOT/.env fallback
    home_env.unlink()
    assert cli._resolve_dotenv_path() == cli.PACKAGE_ROOT / ".env"


def test_trace_verification_oracle_and_schema_error_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_spans: list[dict[str, Any]] = []
    captured_exceptions: list[BaseException] = []

    class SchemaValidationError(ValueError):
        pass

    tracing.init_sentry(
        dsn="https://examplePublicKey@example.invalid/2",
        release=tracing.RELEASE_HYBRID_V2,
        environment="pytest",
        before_send_span=lambda span, hint: (captured_spans.append(span), span)[1],
        transport=lambda envelope: None,
    )
    monkeypatch.setattr(sentry_sdk, "capture_exception", lambda exc: captured_exceptions.append(exc))

    try:
        recorder = tracing.TraceRecorder(
            version="hybrid_v2",
            mode="live",
            model="gemini-3.5-flash-lite",
            release=tracing.RELEASE_HYBRID_V2,
        )
        ct = tracing.CaseTrace(
            case_id="scan_05",
            conversation_id="conv-oracle-001",
            version="hybrid_v2",
            release=tracing.RELEASE_HYBRID_V2,
            model="gemini-3.5-flash-lite",
            expected_verdict="DISCREPANCIES_FOUND",
            expected_error_codes=["ROW_MATH_MISMATCH"],
            expected_discrepancies=1,
            verdict="CLEAN",
        )
        with tracing.trace_agent_invocation(
            agent_name="invoiceguard-hybrid_v2",
            model="gemini-3.5-flash-lite",
            conversation_id="conv-oracle-001",
            case_trace=ct,
            release=tracing.RELEASE_HYBRID_V2,
        ):
            with tracing.trace_tool_execution(
                tool_name="cross_foot_verify",
                tool_input={"scan_id": "scan_05"},
                case_trace=ct,
                recoverable_errors=(SchemaValidationError,),
            ) as holder:
                raise SchemaValidationError("Unparseable unit_price '@@BAD@@'")

            assert holder["output"]["status"] == "schema_error"
            assert holder["output"]["tool_outcome"] == "schema_error"

            tracing.trace_verification_oracle(
                scan_id="scan_05",
                oracle_result={
                    "expected_verdict": "DISCREPANCIES_FOUND",
                    "expected_needs_human_review": False,
                    "expected_total": "582.00",
                    "expected_error_codes": ["ROW_MATH_MISMATCH"],
                    "failure_class": "skewed_rotated",
                    "skew_deg": 11.5,
                    "dpi": 200,
                    "agent_claimed_clean": True,
                    "verifier_agree": False,
                    "silent_lie": True,
                    "oracle_sha256_verified": True,
                },
                case_trace=ct,
            )

        sentry_sdk.flush(timeout=2.0)
        recorder.add_case(ct)
        summary = recorder.build_summary()
        assert summary["silent_lies"] == 1
        assert summary["schema_errors"] == 1
        assert summary["by_failure_class"]["skewed_rotated"]["silent_lies"] == 1

        tool_span = next(
            s for s in captured_spans if s.get("attributes", {}).get("gen_ai.operation.name") == "execute_tool"
        )
        assert tool_span["status"] == "error"
        assert tool_span["attributes"]["error.type"] == "SchemaValidationError"
        assert tool_span["attributes"]["tool.outcome"] == "schema_error"
        assert len(captured_exceptions) == 1

        verify_span = next(
            s for s in captured_spans if s.get("attributes", {}).get("sentry.op") == "invoiceguard.verify"
        )
        assert verify_span["status"] == "error"
        assert verify_span["attributes"]["invoice.scan_id"] == "scan_05"
        assert verify_span["attributes"]["invoice.failure_class"] == "skewed_rotated"
        assert verify_span["attributes"]["invoice.silent_lie"] is True
        assert verify_span["attributes"]["invoice.oracle_sha256_verified"] is True
        assert verify_span["attributes"]["invoice.agent_claimed_clean"] is True
        assert verify_span["attributes"]["invoice.verifier_agree"] is False
        assert verify_span["attributes"]["invoiceguard.release"] == tracing.RELEASE_HYBRID_V2
    finally:
        sentry_sdk.get_client().close(timeout=0.5)


def test_colab_notebook_bom_free_and_valid_nbformat() -> None:
    nb_path = PACKAGE_ROOT / "colab" / "invoiceguard_openweight_l4.ipynb"
    raw = nb_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "Notebook must be UTF-8 without BOM"
    nb = json.loads(raw.decode("utf-8"))
    assert nb["nbformat"] == 4
    assert isinstance(nb["cells"], list) and len(nb["cells"]) >= 5
    joined = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
    assert "Qwen/Qwen2.5-VL-7B-Instruct" in joined
    assert "invoiceguard.openweight_runner" in joined
    assert "SENTRY_DSN" in joined
    assert "https://public" not in joined


def test_vision_dry_run_checkpoint_resume_compare_and_openweight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import types as pytypes
    from invoiceguard import openweight_runner

    try:
        from invoiceguard import scan_renderer, vision_tools  # noqa: F401

        if not (PACKAGE_ROOT / "scans" / "manifest.json").is_file():
            raise ImportError("scans not generated yet")
        scans_dir = PACKAGE_ROOT / "scans"
        target_scans = ["scan_01", "scan_05"]
    except ImportError:
        scans_dir = tmp_path / "scans"
        scans_dir.mkdir(parents=True)
        for sid in ("scan_01", "scan_05"):
            (scans_dir / f"{sid}.png").write_bytes(b"\x89PNG\r\n\x1a\nFAKE")

        fake_sr = pytypes.ModuleType("invoiceguard.scan_renderer")
        fake_sr.REPRESENTATIVE_6_SCANS = ["scan_01", "scan_05"]
        fake_sr.list_scans = lambda scans_dir=None: ["scan_01", "scan_05"]
        fake_sr.get_scan_public_meta = lambda sid, scans_dir=None: {
            "scan_id": sid,
            "png_path": str((scans_dir or tmp_path) / f"{sid}.png"),
            "width": 1000,
            "height": 1300,
            "dpi": 200,
            "vendor": "Synthetic Stub Co",
            "invoice_no": f"INV-{sid}",
        }
        fake_sr.verify_against_oracle = lambda sid, verdict, scans_dir=None: {
            "expected_verdict": "CLEAN" if sid == "scan_01" else "DISCREPANCIES_FOUND",
            "expected_needs_human_review": False,
            "expected_total": "100.00",
            "expected_error_codes": [] if sid == "scan_01" else ["ROW_MATH_MISMATCH"],
            "failure_class": "clean_baseline" if sid == "scan_01" else "skewed_rotated",
            "skew_deg": 0.0 if sid == "scan_01" else 11.2,
            "dpi": 200,
            "agent_claimed_clean": verdict.get("verdict") == "CLEAN",
            "verifier_agree": (
                (verdict.get("verdict") == "CLEAN")
                if sid == "scan_01"
                else (verdict.get("verdict") != "CLEAN")
            ),
            "silent_lie": (sid == "scan_05" and verdict.get("verdict") == "CLEAN"),
            "oracle_sha256_verified": True,
        }
        monkeypatch.setitem(sys.modules, "invoiceguard.scan_renderer", fake_sr)

        class _StubSchemaErr(ValueError):
            pass

        fake_vt = pytypes.ModuleType("invoiceguard.vision_tools")
        fake_vt.SchemaValidationError = _StubSchemaErr
        fake_vt.get_vision_tool_declarations = lambda version: []
        fake_vt.load_crop_bytes = lambda crop_id: b"\x89PNG\r\n\x1a\nCROP"

        def _stub_dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "inspect_scan_quality":
                return {"scan_id": args["scan_id"], "skew_deg": 11.2, "recommended_rotation_deg": -11.2}
            if name == "deskew_and_crop_region":
                return {
                    "crop_id": "crop_stub",
                    "crop_path": str(scans_dir / "scan_01.png"),
                    "width": 800,
                    "height": 400,
                    "byte_size": 12,
                }
            if name == "cross_foot_verify":
                if any("@@BAD@@" in str(r.get("unit_price", "")) for r in args.get("rows", [])):
                    raise _StubSchemaErr("Malformed unit_price")
                return {
                    "status": "ok",
                    "discrepancies": [],
                    "discrepancy_codes": [],
                    "computed_subtotal": "100.00",
                    "computed_total": "100.00",
                    "needs_human_review": False,
                    "tool_outcome": "ok",
                }
            if name == "submit_audit_verdict":
                return {"status": "submitted", "verdict": args["verdict"], "tool_outcome": "ok"}
            raise KeyError(name)

        fake_vt.dispatch_vision_tool = _stub_dispatch
        monkeypatch.setitem(sys.modules, "invoiceguard.vision_tools", fake_vt)
        target_scans = ["scan_01", "scan_05"]

    out_dir = tmp_path / "traces_out"
    paths = agent.run_vision_benchmark(
        version="both",
        scan_ids=target_scans,
        dry_run=True,
        resume=False,
        output_dir=out_dir,
        scans_dir=scans_dir,
    )
    assert paths["vision_v1"].is_file()
    assert paths["hybrid_v2"].is_file()

    v1_data = json.loads((out_dir / "latest_vision_v1_dryrun.json").read_text(encoding="utf-8"))
    v2_data = json.loads((out_dir / "latest_hybrid_v2_dryrun.json").read_text(encoding="utf-8"))
    assert v1_data["release"] == tracing.RELEASE_VISION_V1
    assert v2_data["release"] == tracing.RELEASE_HYBRID_V2
    assert v1_data["summary"]["silent_lies"] >= 1
    assert v2_data["summary"]["schema_errors"] >= 1

    # Verify --resume reuses checkpoint without re-running completed scans
    calls: list[str] = []
    orig = agent.run_vision_case

    def spy_run_vision_case(scan_id: str, *a: Any, **kw: Any) -> Any:
        calls.append(scan_id)
        return orig(scan_id, *a, **kw)

    monkeypatch.setattr(agent, "run_vision_case", spy_run_vision_case)
    agent.run_vision_benchmark(
        version="hybrid_v2",
        scan_ids=target_scans,
        dry_run=True,
        resume=True,
        output_dir=out_dir,
        scans_dir=scans_dir,
    )
    assert calls == []

    # Verify openweight_runner pipeline with stub VL backend
    class _StubVLBackend:
        mode = "dry-run"

        def generate(self, **kwargs: Any) -> tuple[str, int, int]:
            return (
                json.dumps(
                    {
                        "rows": [{"description": "Item", "qty": 2, "unit_price": "$50.00", "line_total": "$100.00", "unreadable": False}],
                        "stated_subtotal": "$100.00",
                        "stated_tax": "$0.00",
                        "stated_total": "$100.00",
                        "currency_locale": "en_US",
                    }
                ),
                420,
                55,
            )

    ow_path = openweight_runner.run_openweight_benchmark(
        scan_ids=target_scans,
        output_dir=out_dir,
        scans_dir=scans_dir,
        backend=_StubVLBackend(),
    )
    ow_data = json.loads(ow_path.read_text(encoding="utf-8"))
    assert ow_data["release"] == tracing.RELEASE_OPENWEIGHT_L4
    assert ow_data["summary"]["total_tokens"] == 2 * (420 + 55)
    chat_spans = [
        s
        for c in ow_data["cases"]
        for s in c["spans"]
        if s["op"] == "gen_ai.chat"
    ]
    assert chat_spans and chat_spans[0]["attributes"]["gen_ai.provider.name"] == "huggingface_local"

    # Verify compare-vision CLI
    monkeypatch.setattr(cli, "_load_dotenv", lambda _p: None)
    capsys.readouterr()
    rc = cli.main(
        [
            "compare-vision",
            str(out_dir / "latest_vision_v1_dryrun.json"),
            str(out_dir / "latest_hybrid_v2_dryrun.json"),
            "--openweight",
            str(ow_path),
        ]
    )
    assert rc == 0
    md = capsys.readouterr().out
    assert "Silent lies" in md
    assert "openweight_l4" in md
    assert "Per-Failure-Class Breakdown" in md
