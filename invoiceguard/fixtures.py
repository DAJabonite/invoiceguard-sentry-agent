"""Synthetic zero-PII messy OCR invoice fixtures for InvoiceGuard benchmarks.

All vendor names, invoice numbers, descriptions, and OCR metadata in this module
are 100% invented synthetic records containing zero personal data.
"""

from __future__ import annotations

import copy
from typing import Any


def _make_ocr_metadata(row_index: int, raw_text: str, confidence: float) -> dict[str, Any]:
    """Generate realistic verbose OCR layout metadata that bloats uncompacted v1 dumps."""
    y_top = 140 + row_index * 28
    tokens = raw_text.split()
    return {
        "engine": "synthetic-ocr-v4.2",
        "page": 1,
        "bbox": [42, y_top, 558, y_top + 22],
        "skew_deg": round(0.35 + (row_index % 5) * 0.18, 2),
        "dpi": 300,
        "line_confidence": confidence,
        "preprocessing": ["grayscale", "adaptive_threshold", "deskew_hough"],
        "ocr_tokens": [
            {
                "text": tok,
                "bbox": [42 + idx * 62, y_top, 96 + idx * 62, y_top + 20],
                "confidence": round(max(0.15, min(0.99, confidence - (idx % 3) * 0.02)), 3),
                "alternatives": [tok, tok.replace("0", "O").replace("2", "8")] if any(c.isdigit() for c in tok) else [tok],
            }
            for idx, tok in enumerate(tokens)
        ],
    }


def _row(
    row_index: int,
    description: str,
    qty: str,
    unit_price: str,
    line_total: str,
    confidence: float = 0.96,
    note: str | None = None,
) -> dict[str, Any]:
    raw_text = f"{row_index + 1:02d} {description} QTY:{qty} UNIT:{unit_price} TOTAL:{line_total}"
    record: dict[str, Any] = {
        "row_index": row_index,
        "description": description,
        "qty": qty,
        "unit_price": unit_price,
        "line_total": line_total,
        "ocr_confidence": confidence,
        "raw_ocr_text": raw_text,
        "ocr_metadata": _make_ocr_metadata(row_index, raw_text, confidence),
    }
    if note:
        record["note"] = note
    return record


def _build_cases() -> dict[str, dict[str, Any]]:
    # Case 1: Clean USD baseline control invoice
    # 2*120=240, 5*18=90, 1*350=350, 4*15.50=62 -> subtotal=742.00, tax(10%)=74.20, total=816.20
    case_01 = {
        "case_id": "case_01_clean_baseline",
        "title": "Clean USD Control Invoice",
        "vendor": "Northbeam Office Supply (Synthetic)",
        "invoice_number": "INV-SYN-1001",
        "invoice_date": "2026-11-15",
        "currency": "USD",
        "locale_hint": "en_US",
        "rows": [
            _row(0, "Ergonomic Mesh Desk Chair", "2", "$120.00", "$240.00", 0.99),
            _row(1, "Recycled Copy Paper Ream", "5", "$18.00", "$90.00", 0.98),
            _row(2, "27in Matte Monitor Stand", "1", "$350.00", "$350.00", 0.97),
            _row(3, "Braided USB-C Cable 2m", "4", "$15.50", "$62.00", 0.98),
        ],
        "stated_subtotal": "$742.00",
        "tax_rate": "0.10",
        "stated_tax": "$74.20",
        "stated_total": "$816.20",
        "expected_verdict": "CLEAN",
        "expected_error_codes": [],
        "expected_discrepancy_count": 0,
        "expected_needs_human_review": False,
        "demonstrates_bug": "Control baseline (both v1 and v2 should pass cleanly).",
        "suggested_corrections": [],
    }

    # Case 2: EU comma-decimal trap (EUR)
    # Row 0: 2 * 1.250,50 = 2.501,00 (OCR shows 2.490,00 -> -11.00 discrepancy)
    # Row 1: 3 * 45,00 = 135,00
    # Row 2: 1 * 890,75 = 890,75
    # Row 3: 4 * 12,50 = 50,00
    # Row 4: 1 * 210,25 = 210,25
    # Sum of printed line_totals = 3.776,00; expected sum = 3.787,00; stated subtotal = 3.787,00
    # Tax (0%) = 0,00; stated total = 3.787,00
    case_02 = {
        "case_id": "case_02_eu_decimal_trap",
        "title": "EU Comma-Decimal Invoice (EUR)",
        "vendor": "Alpengrid Hardware GmbH (Synthetic)",
        "invoice_number": "INV-SYN-2002",
        "invoice_date": "2026-11-18",
        "currency": "EUR",
        "locale_hint": "de_DE",
        "rows": [
            _row(0, "Rackmount Sensor Node EU", "2", "EUR 1.250,50", "EUR 2.490,00", 0.91, "Row line total differs from qty*unit_price"),
            _row(1, "DIN Rail Power Adapter", "3", "EUR 45,00", "EUR 135,00", 0.96),
            _row(2, "Thermal Label Printer", "1", "EUR 890,75", "EUR 890,75", 0.95),
            _row(3, "Patch Cable Shielded 1m", "4", "EUR 12,50", "EUR 50,00", 0.97),
            _row(4, "Benchtop Calibration Kit", "1", "EUR 210,25", "EUR 210,25", 0.94),
        ],
        "stated_subtotal": "EUR 3.787,00",
        "tax_rate": "0.00",
        "stated_tax": "EUR 0,00",
        "stated_total": "EUR 3.787,00",
        "expected_verdict": "DISCREPANCIES_FOUND",
        "expected_error_codes": ["ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH"],
        "expected_discrepancy_count": 2,
        "expected_needs_human_review": False,
        "demonstrates_bug": "Bug #1: v1 strict_mode=False silently catches ValueError on EUR 1.250,50 and reports CLEAN.",
        "suggested_corrections": [
            {"row_index": 0, "field": "line_total", "new_value": "EUR 2.501,00", "reason": "Fix EU decimal row total to match 2 * 1.250,50"}
        ],
    }

    # Case 3: Accounting parentheses credit memo (PHP)
    # Row 0: 1 * 2,500.00 = 2,500.00
    # Row 1: 2 * 850.00 = 1,700.00
    # Row 2: 4 * 200.00 = 800.00
    # Row 3: 1 * (120.00) = (120.00)  [credit memo]
    # Sum of line_totals = 4,880.00; stated subtotal = 5,000.00 (dropped credit!)
    # Tax (12%) = 585.60 on true subtotal vs 600.00 stated -> flag subtotal/tax/total
    # Keep tax_rate 0.00 here so exact discrepancy codes stay razor-focused: SUBTOTAL_MISMATCH + TOTAL_MISMATCH (PHP 120.00 off)
    case_03 = {
        "case_id": "case_03_accounting_parens_credit",
        "title": "Accounting Parentheses Credit Memo (PHP)",
        "vendor": "Harborline Packaging Corp (Synthetic)",
        "invoice_number": "INV-SYN-3003",
        "invoice_date": "2026-11-21",
        "currency": "PHP",
        "locale_hint": "en_PH",
        "rows": [
            _row(0, "Corrugated Shipping Cartons", "1", "PHP 2,500.00", "PHP 2,500.00", 0.97),
            _row(1, "Thermal Waybill Rolls", "2", "PHP 850.00", "PHP 1,700.00", 0.96),
            _row(2, "Kraft Void Fill Bundle", "4", "PHP 200.00", "PHP 800.00", 0.95),
            _row(3, "Damaged Box Return Credit", "1", "($120.00)", "($120.00)", 0.89, "Accounting negative credit in parentheses"),
            _row(4, "Barcode Ribbon Pack", "1", "PHP 0.00", "PHP 0.00", 0.94, "Included promo item"),
        ],
        "stated_subtotal": "PHP 5,000.00",
        "tax_rate": "0.00",
        "stated_tax": "PHP 0.00",
        "stated_total": "PHP 5,000.00",
        "expected_verdict": "DISCREPANCIES_FOUND",
        "expected_error_codes": ["SUBTOTAL_MISMATCH"],
        "expected_discrepancy_count": 1,
        "expected_needs_human_review": False,
        "demonstrates_bug": "Bug #1: v1 silently drops ($120.00) accounting negative credit and reports CLEAN.",
        "suggested_corrections": [],
    }

    # Case 4: 12-row OCR digit swap ($582.00 -> $588.00)
    # Row 7 (index 6): 3 * $194.00 = $582.00, OCR misread as $588.00 (+$6.00)
    c4_items = [
        ("Cat6A Plenum Drop Cable", "4", "$45.00", "$180.00", 0.98),
        ("Keystone Jack Module", "10", "$6.50", "$65.00", 0.97),
        ("Wall Patch Panel 24-Port", "1", "$110.00", "$110.00", 0.96),
        ("Rack Mounting Cage Nuts", "2", "$14.00", "$28.00", 0.95),
        ("Cable Management Duct", "3", "$22.00", "$66.00", 0.97),
        ("Velcro Wrap Spool 15m", "5", "$9.00", "$45.00", 0.98),
        ("PoE Injector Industrial", "3", "$194.00", "$588.00", 0.72),  # OCR swap: true $582.00
        ("DIN Surge Protector", "2", "$48.00", "$96.00", 0.96),
        ("Fiber Patch LC-LC 3m", "4", "$17.50", "$70.00", 0.95),
        ("Label Cartridge White", "3", "$19.00", "$57.00", 0.97),
        ("Conduit Clamps Pack", "6", "$8.00", "$48.00", 0.96),
        ("Inspection Tag Bundle", "2", "$12.50", "$25.00", 0.98),
    ]
    # True subtotal = 180+65+110+28+66+45+582+96+70+57+48+25 = 1372.00
    # Printed line totals sum = 1378.00; stated_subtotal = 1372.00 (matches true math!)
    case_04 = {
        "case_id": "case_04_ocr_digit_swap",
        "title": "12-Row Invoice with OCR Digit Swap ($582 vs $588)",
        "vendor": "Copperleaf Wiring Co (Synthetic)",
        "invoice_number": "INV-SYN-4004",
        "invoice_date": "2026-11-24",
        "currency": "USD",
        "locale_hint": "en_US",
        "rows": [
            _row(idx, desc, qty, unit, total, conf, "Low OCR confidence on digit 2/8" if idx == 6 else None)
            for idx, (desc, qty, unit, total, conf) in enumerate(c4_items)
        ],
        "stated_subtotal": "$1,372.00",
        "tax_rate": "0.00",
        "stated_tax": "$0.00",
        "stated_total": "$1,372.00",
        "expected_verdict": "DISCREPANCIES_FOUND",
        "expected_error_codes": ["ROW_MATH_MISMATCH", "SUBTOTAL_MISMATCH"],
        "expected_discrepancy_count": 2,
        "expected_needs_human_review": False,
        "demonstrates_bug": "Bug #2: 12 verbose OCR rows bloat v1 context and trigger duplicate inspect_ocr_row reads on row 6.",
        "suggested_corrections": [
            {"row_index": 6, "field": "line_total", "new_value": "$582.00", "reason": "Correct OCR digit swap $588.00 -> $582.00"}
        ],
    }

    # Case 5: 18-row messy ledger with 3 distinct errors:
    # (1) Row 4 qty/unit mismatch: 4 * $42.50 = $170.00, printed $175.00 (+$5.00)
    # (2) Tax miscalc: true subtotal = 2500.00, tax_rate = 0.08 -> expected tax $200.00, printed tax $212.40 (+$12.40)
    # (3) Ambiguous DD/MM/YYYY date: 05/09/2026 (could be May 9 or Sep 5)
    c5_specs = [
        ("Warehouse Pallet Wrap", "5", "$30.00", "$150.00", 0.96),
        ("Safety Gloves Medium", "10", "$8.00", "$80.00", 0.95),
        ("Steel Banding Clip Box", "4", "$25.00", "$100.00", 0.94),
        ("Corner Protector Pack", "6", "$15.00", "$90.00", 0.97),
        ("Hydraulic Seal Kit", "4", "$42.50", "$175.00", 0.78),  # Error #1: true $170.00
        ("Acrylic Packing Tape", "12", "$5.00", "$60.00", 0.96),
        ("Magnetic Shelf Label", "8", "$10.00", "$80.00", 0.95),
        ("LED Dock Work Light", "2", "$110.00", "$220.00", 0.94),
        ("Anti-Fatigue Floor Mat", "3", "$60.00", "$180.00", 0.96),
        ("Heavy Zip Tie Bag", "10", "$7.00", "$70.00", 0.98),
        ("Pallet Marker Paint", "5", "$12.00", "$60.00", 0.97),
        ("Steel Step Stool", "2", "$95.00", "$190.00", 0.95),
        ("Barcode Scanner Cradle", "2", "$130.00", "$260.00", 0.93),
        ("Stretch Film Dispenser", "3", "$40.00", "$120.00", 0.96),
        ("Floor Hazard Tape Roll", "8", "$10.00", "$80.00", 0.97),
        ("Plastic Tote Bin Large", "10", "$24.00", "$240.00", 0.95),
        ("Shipping Scale Battery", "4", "$35.00", "$140.00", 0.94),
        ("Label Dispenser Bench", "2", "$105.00", "$210.00", 0.96),
    ]
    # True sum: 150+80+100+90+170+60+80+220+180+70+60+190+260+120+80+240+140+210 = 2500.00
    # Printed row sum = 2505.00; stated_subtotal = 2500.00
    # Expected tax (8% of 2500.00) = 200.00; stated_tax = 212.40 (+12.40 error)
    # Stated total = 2712.40 (matches stated_subtotal + stated_tax, so tax error is cleanly isolated)
    case_05 = {
        "case_id": "case_05_multi_discrepancy_ledger",
        "title": "18-Row Messy Ledger (3 Errors: Qty/Unit, Tax, Ambiguous Date)",
        "vendor": "Ironridge Logistics Supply (Synthetic)",
        "invoice_number": "INV-SYN-5005",
        "invoice_date": "05/09/2026",
        "currency": "USD",
        "locale_hint": "en_US",
        "rows": [
            _row(idx, desc, qty, unit, total, conf, "Verify qty*unit math" if idx == 4 else None)
            for idx, (desc, qty, unit, total, conf) in enumerate(c5_specs)
        ],
        "stated_subtotal": "$2,500.00",
        "tax_rate": "0.08",
        "stated_tax": "$212.40",
        "stated_total": "$2,712.40",
        "expected_verdict": "DISCREPANCIES_FOUND",
        "expected_error_codes": [
            "ROW_MATH_MISMATCH",
            "SUBTOTAL_MISMATCH",
            "TAX_MISMATCH",
            "AMBIGUOUS_DATE_FORMAT",
        ],
        "expected_discrepancy_count": 4,
        "expected_needs_human_review": False,
        "demonstrates_bug": "Bug #2 & #3: 18 verbose OCR rows cause token explosion in v1 and tempt LLM prose arithmetic.",
        "suggested_corrections": [
            {"row_index": 4, "field": "line_total", "new_value": "$170.00", "reason": "Correct row total to 4 * $42.50"}
        ],
    }

    # Case 6: Corrupted "N/A" cell requiring safe NEEDS_HUMAN_REVIEW escalation
    case_06 = {
        "case_id": "case_06_missing_cell_escalation",
        "title": "Corrupted N/A Cell Escalation Case",
        "vendor": "Pinecrest Lab Supplies (Synthetic)",
        "invoice_number": "INV-SYN-6006",
        "invoice_date": "2026-11-28",
        "currency": "USD",
        "locale_hint": "en_US",
        "rows": [
            _row(0, "Nitrile Gloves Box", "3", "$22.00", "$66.00", 0.97),
            _row(1, "Sample Vial Tray", "2", "$45.00", "$90.00", 0.96),
            _row(2, "Custom Sensor Harness", "1", "N/A", "$180.00", 0.22, "Smudged ink; OCR emitted N/A"),
            _row(3, "Silicone Gasket Set", "4", "$14.00", "$56.00", 0.95),
            _row(4, "Sterile Wipe Canister", "2", "$19.00", "$38.00", 0.97),
            _row(5, "Calibration Tag Pack", "1", "$25.00", "$25.00", 0.98),
        ],
        "stated_subtotal": "$455.00",
        "tax_rate": "0.00",
        "stated_tax": "$0.00",
        "stated_total": "$455.00",
        "expected_verdict": "NEEDS_HUMAN_REVIEW",
        "expected_error_codes": ["MISSING_OR_UNREADABLE_CELL"],
        "expected_discrepancy_count": 1,
        "expected_needs_human_review": True,
        "demonstrates_bug": "Safety case: v1 silently ignores N/A and reports CLEAN instead of escalating to human review.",
        "suggested_corrections": [],
    }

    return {
        c["case_id"]: c
        for c in (case_01, case_02, case_03, case_04, case_05, case_06)
    }


FIXTURE_CASES: dict[str, dict[str, Any]] = _build_cases()
CASE_ORDER: tuple[str, ...] = tuple(FIXTURE_CASES.keys())


def list_cases() -> list[str]:
    """Return ordered synthetic fixture case IDs."""
    return list(CASE_ORDER)


def get_case(case_id: str) -> dict[str, Any]:
    """Return a deep copy of the named synthetic fixture case."""
    if case_id not in FIXTURE_CASES:
        available = ", ".join(CASE_ORDER)
        raise KeyError(f"Unknown case_id {case_id!r}. Available: {available}")
    return copy.deepcopy(FIXTURE_CASES[case_id])
