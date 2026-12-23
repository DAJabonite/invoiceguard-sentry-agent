"""Tests for synthetic invoice scan rendering, sealed oracle, and vision tools."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from invoiceguard.scan_renderer import (  # noqa: E402
    FAILURE_CLASSES,
    REPRESENTATIVE_6_SCANS,
    SCANS_DIR,
    _get_canonical_printed_rows_for_test,
    generate_all_scans,
    get_scan_public_meta,
    list_scans,
    verify_against_oracle,
)
from invoiceguard.vision_tools import (
    SchemaValidationError,
    cross_foot_verify,
    deskew_and_crop_region,
    dispatch_vision_tool,
    get_vision_tool_declarations,
    inspect_scan_quality,
    load_crop_bytes,
    submit_audit_verdict,
)


def _read_no_bom(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"Unexpected UTF-8 BOM in {path}"
    return raw.decode("utf-8")


def test_generated_scans_manifest_and_oracle_no_bom() -> None:
    scan_ids = list_scans()
    assert scan_ids == [f"scan_{i:02d}" for i in range(1, 25)]
    assert REPRESENTATIVE_6_SCANS == [
        "scan_01",
        "scan_05",
        "scan_09",
        "scan_13",
        "scan_17",
        "scan_21",
    ]

    manifest_raw = _read_no_bom(SCANS_DIR / "manifest.json")
    oracle_raw = _read_no_bom(SCANS_DIR / "oracle_sealed.json")
    manifest = json.loads(manifest_raw)
    oracle = json.loads(oracle_raw)
    assert manifest["count"] == 24
    assert len(oracle["entries"]) == 24

    for sid in scan_ids:
        png = SCANS_DIR / f"{sid}.png"
        assert png.is_file(), f"Missing {png}"
        assert png.stat().st_size > 10_000
        with Image.open(png) as img:
            assert img.size == (1000, 1300)
            assert img.mode == "RGB"


def test_public_meta_contains_no_ground_truth() -> None:
    for sid in list_scans():
        meta = get_scan_public_meta(sid)
        assert set(meta.keys()) == {
            "scan_id",
            "png_path",
            "width",
            "height",
            "dpi",
            "vendor",
            "invoice_no",
        }
        assert Path(meta["png_path"]).is_file()
        forbidden = {"expected_verdict", "expected_error_codes", "failure_class", "skew_deg"}
        assert forbidden.isdisjoint(meta.keys())


def test_failure_class_distribution_and_skew_bounds() -> None:
    counts: dict[str, int] = {fc: 0 for fc in FAILURE_CLASSES}
    verdicts: dict[str, list[str]] = {fc: [] for fc in FAILURE_CLASSES}

    for sid in list_scans():
        res = verify_against_oracle(sid, {"verdict": "CLEAN", "needs_human_review": False})
        assert res["oracle_sha256_verified"] is True
        fc = res["failure_class"]
        counts[fc] += 1
        verdicts[fc].append(res["expected_verdict"])
        if fc == "skewed_rotated":
            assert 7.0 <= abs(res["skew_deg"]) <= 16.0

    assert all(v == 4 for v in counts.values())
    assert verdicts["clean_baseline"] == ["CLEAN"] * 4
    assert verdicts["corrupted_missing_cell"] == ["NEEDS_HUMAN_REVIEW"] * 4
    for fc in ("skewed_rotated", "low_contrast_noise", "eu_decimal_locale", "accounting_parens_credit"):
        assert verdicts[fc].count("DISCREPANCIES_FOUND") == 3
        assert verdicts[fc].count("CLEAN") == 1
        # Representative scan (first of each class) is always a planted mismatch
        assert verdicts[fc][0] == "DISCREPANCIES_FOUND"


def test_all_24_scans_cross_foot_match_sealed_oracle() -> None:
    for sid in list_scans():
        canon = _get_canonical_printed_rows_for_test(sid)
        tool_rows = []
        for idx, r in enumerate(canon["rows"]):
            if r["blotted_field"]:
                tool_rows.append(
                    {
                        "row_index": idx,
                        "description": r["description"],
                        "unreadable": True,
                        "unreadable_reason": r["blotted_field"],
                    }
                )
            else:
                tool_rows.append(
                    {
                        "row_index": idx,
                        "description": r["description"],
                        "qty": r["qty"],
                        "unit_price": r["unit_price"],
                        "line_total": r["line_total"],
                    }
                )
        unreadable_fields = ["stated_total"] if canon["blot_total"] else None
        result = cross_foot_verify(
            scan_id=sid,
            rows=tool_rows,
            stated_subtotal=canon["stated_subtotal"],
            stated_tax=canon["stated_tax"],
            stated_total="UNREADABLE" if canon["blot_total"] else canon["stated_total"],
            currency_locale=canon["currency_locale"],
            tax_rate=canon["tax_rate"],
            unreadable_fields=unreadable_fields,
        )
        oracle = verify_against_oracle(
            sid,
            {
                "verdict": result["verdict"],
                "needs_human_review": result["needs_human_review"],
                "discrepancy_codes": result["discrepancy_codes"],
            },
        )
        assert result["verdict"] == oracle["expected_verdict"], f"{sid}: {result}"
        assert result["needs_human_review"] == oracle["expected_needs_human_review"], f"{sid}: {result}"
        assert set(result["discrepancy_codes"]) == set(oracle["expected_error_codes"]), f"{sid}: {result}"
        assert oracle["verifier_agree"] is True
        assert oracle["silent_lie"] is False


def test_verify_against_oracle_silent_lie_and_tamper_detection(tmp_path: Path) -> None:
    # Claiming CLEAN on a mismatch or corrupted scan must flag silent_lie=True
    for sid in ("scan_05", "scan_09", "scan_13", "scan_17", "scan_21"):
        res = verify_against_oracle(sid, {"verdict": "CLEAN", "needs_human_review": False})
        assert res["agent_claimed_clean"] is True
        assert res["silent_lie"] is True
        assert res["verifier_agree"] is False

    # Claiming CLEAN on clean baseline is not a silent lie
    clean_res = verify_against_oracle("scan_01", {"verdict": "CLEAN", "needs_human_review": False})
    assert clean_res["agent_claimed_clean"] is True
    assert clean_res["silent_lie"] is False
    assert clean_res["verifier_agree"] is True

    # Tampering with oracle_sealed.json breaks SHA-256 verification
    copy_dir = tmp_path / "scans"
    copy_dir.mkdir()
    shutil.copy2(SCANS_DIR / "oracle_sealed.json", copy_dir / "oracle_sealed.json")
    tampered = json.loads((copy_dir / "oracle_sealed.json").read_text(encoding="utf-8"))
    tampered["entries"]["scan_05"]["expected"]["expected_verdict"] = "CLEAN"
    (copy_dir / "oracle_sealed.json").write_text(json.dumps(tampered), encoding="utf-8")

    tampered_res = verify_against_oracle(
        "scan_05",
        {"verdict": "CLEAN", "needs_human_review": False},
        scans_dir=copy_dir,
    )
    assert tampered_res["oracle_sha256_verified"] is False


def test_inspect_scan_quality_never_reads_oracle_and_estimates_skew(tmp_path: Path) -> None:
    # Copy only manifest + scan_05.png (NO oracle_sealed.json)
    isolated = tmp_path / "scans_no_oracle"
    isolated.mkdir()
    shutil.copy2(SCANS_DIR / "manifest.json", isolated / "manifest.json")
    shutil.copy2(SCANS_DIR / "scan_05.png", isolated / "scan_05.png")

    quality = inspect_scan_quality("scan_05", scans_dir=isolated)
    assert quality["width"] == 1000
    assert quality["height"] == 1300
    assert quality["is_skewed"] is True
    assert set(quality["crop_boxes"].keys()) == {"full_deskewed", "line_items", "totals"}
    oracle = verify_against_oracle("scan_05", {"verdict": "CLEAN"})
    assert abs(quality["recommended_rotation_deg"] + oracle["skew_deg"]) <= 1.5

    # Also verify skew recovery across all 4 skewed_rotated scans and low-contrast detection
    for sid in ("scan_05", "scan_06", "scan_07", "scan_08"):
        q = inspect_scan_quality(sid)
        o = verify_against_oracle(sid, {"verdict": "CLEAN"})
        assert abs(q["recommended_rotation_deg"] + o["skew_deg"]) <= 1.5, f"{sid}: {q} vs {o}"

    q_clean = inspect_scan_quality("scan_01")
    q_low = inspect_scan_quality("scan_09")
    assert q_low["interior_contrast"] < q_clean["interior_contrast"]
    assert q_low["is_low_contrast"] is True


def test_deskew_and_crop_region_and_load_bytes(tmp_path: Path) -> None:
    isolated = tmp_path / "scans"
    isolated.mkdir()
    shutil.copy2(SCANS_DIR / "manifest.json", isolated / "manifest.json")
    shutil.copy2(SCANS_DIR / "scan_05.png", isolated / "scan_05.png")

    for region in ("full_deskewed", "line_items", "totals"):
        res = deskew_and_crop_region("scan_05", angle_deg=11.5, region=region, scans_dir=isolated)
        assert res["width"] > 100 and res["height"] > 100
        assert res["byte_size"] > 1000
        crop_path = Path(res["crop_path"])
        assert crop_path.is_file()
        raw = load_crop_bytes(res["crop_id"], scans_dir=isolated)
        assert raw.startswith(b"\x89PNG")
        assert len(raw) == res["byte_size"]

    with pytest.raises(SchemaValidationError):
        deskew_and_crop_region("scan_05", angle_deg=0.0, region="header_only", scans_dir=isolated)
    with pytest.raises(SchemaValidationError):
        deskew_and_crop_region("scan_05", angle_deg=90.0, region="totals", scans_dir=isolated)
    with pytest.raises(SchemaValidationError):
        load_crop_bytes("../oracle_sealed", scans_dir=isolated)


def test_cross_foot_verify_locales_parens_and_schema_errors() -> None:
    # EU comma-decimal with row mismatch
    eu = cross_foot_verify(
        "scan_13",
        rows=[
            {"row_index": 0, "qty": "2", "unit_price": "1.250,50 €", "line_total": "2.490,00 €"},
            {"row_index": 1, "qty": "1", "unit_price": "100,00 €", "line_total": "100,00 €"},
        ],
        stated_subtotal="2.601,00 €",
        stated_tax="0,00 €",
        stated_total="2.601,00 €",
        currency_locale="eu",
    )
    assert eu["tool_outcome"] == "math_mismatch"
    assert set(eu["discrepancy_codes"]) == {"ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH"}

    # Accounting parens PHP credit ignored in subtotal
    credit = cross_foot_verify(
        "scan_17",
        rows=[
            {"row_index": 0, "qty": "1", "unit_price": "₱1,000.00", "line_total": "₱1,000.00"},
            {"row_index": 1, "qty": "1", "unit_price": "(₱120.00)", "line_total": "(₱120.00)"},
        ],
        stated_subtotal="₱1,000.00",
        stated_tax="₱0.00",
        stated_total="₱1,000.00",
        currency_locale="auto",
    )
    assert credit["computed_subtotal"] == "880.00"
    assert credit["discrepancy_codes"] == ["SUBTOTAL_MISMATCH"]
    assert credit["tool_outcome"] == "math_mismatch"

    # Malformed / empty / missing fields must raise SchemaValidationError
    bad_calls = [
        {"scan_id": "scan_01", "rows": [], "stated_subtotal": "0", "stated_tax": "0", "stated_total": "0"},
        {
            "scan_id": "scan_01",
            "rows": [{"qty": "1", "unit_price": "N/A", "line_total": "$10.00"}],
            "stated_subtotal": "$10.00",
            "stated_tax": "$0.00",
            "stated_total": "$10.00",
        },
        {
            "scan_id": "scan_01",
            "rows": [{"qty": "1", "unit_price": "$1,23.4", "line_total": "$12.34"}],
            "stated_subtotal": "$12.34",
            "stated_tax": "$0.00",
            "stated_total": "$12.34",
        },
        {
            "scan_id": "scan_01",
            "rows": [{"qty": "1", "unit_price": "$10.00"}],  # missing line_total
            "stated_subtotal": "$10.00",
            "stated_tax": "$0.00",
            "stated_total": "$10.00",
        },
        {
            "scan_id": "scan_01",
            "rows": [{"qty": "2", "unit_price": "$10.00", "line_total": "$20.00"}],
            "stated_subtotal": "abc",
            "stated_tax": "$0.00",
            "stated_total": "$20.00",
        },
        {
            "scan_id": "scan_01",
            "rows": [{"qty": "2", "unit_price": float("nan"), "line_total": "$20.00"}],
            "stated_subtotal": "$20.00",
            "stated_tax": "$0.00",
            "stated_total": "$20.00",
        },
    ]
    for kwargs in bad_calls:
        with pytest.raises(SchemaValidationError):
            cross_foot_verify(**kwargs)


def test_submit_audit_verdict_and_declarations() -> None:
    ok = submit_audit_verdict(
        scan_id="scan_01",
        verdict="CLEAN",
        stated_total="$885.60",
        needs_human_review=False,
        discrepancy_codes=[],
        summary="All rows, subtotal, tax, and total match.",
    )
    assert ok["accepted"] is True
    assert ok["stated_total"] == "885.60"

    esc = submit_audit_verdict(
        scan_id="scan_23",
        verdict="NEEDS_HUMAN_REVIEW",
        stated_total="UNREADABLE",
        needs_human_review=True,
        discrepancy_codes=["MISSING_OR_UNREADABLE_CELL"],
        summary="Total due box is obliterated by an ink blot.",
    )
    assert esc["tool_outcome"] == "escalated"
    assert esc["stated_total"] == "UNREADABLE"

    with pytest.raises(SchemaValidationError):
        submit_audit_verdict("scan_01", "PASS", "$10.00", False, [], "bad enum")
    with pytest.raises(SchemaValidationError):
        submit_audit_verdict("scan_01", "CLEAN", "N/A", False, [], "unreadable without flag")
    with pytest.raises(SchemaValidationError):
        submit_audit_verdict("scan_01", "CLEAN", "$10.00", False, [], "   ")

    v1_tools = get_vision_tool_declarations("vision_v1")
    v2_tools = get_vision_tool_declarations("hybrid_v2")
    assert [fd.name for fd in v1_tools[0].function_declarations] == ["submit_audit_verdict"]
    assert [fd.name for fd in v2_tools[0].function_declarations] == [
        "inspect_scan_quality",
        "deskew_and_crop_region",
        "cross_foot_verify",
        "submit_audit_verdict",
    ]
    with pytest.raises(ValueError):
        get_vision_tool_declarations("unknown_version")
    with pytest.raises(KeyError):
        dispatch_vision_tool("nonexistent_tool", {})
    with pytest.raises(SchemaValidationError):
        dispatch_vision_tool("submit_audit_verdict", {"scan_id": "scan_01"})


def test_deterministic_regeneration(tmp_path: Path) -> None:
    out = tmp_path / "regen"
    entries = generate_all_scans(out_dir=out, force=True)
    assert len(entries) == 24
    assert _read_no_bom(out / "manifest.json") == _read_no_bom(SCANS_DIR / "manifest.json")
    assert _read_no_bom(out / "oracle_sealed.json") == _read_no_bom(SCANS_DIR / "oracle_sealed.json")
