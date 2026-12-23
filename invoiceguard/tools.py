"""Deterministic Python invoice auditing tools for InvoiceGuard.

Tools intentionally expose a ``strict_mode`` switch on ``parse_and_verify_invoice``
and a ``compact`` switch on ``list_invoice_rows`` so the benchmark reproduces
authentic v1 failure modes vs trace-driven v2 fixes:

- v1 (``strict_mode=False``, ``compact=False``):
  - Bloats context with full OCR bounding-box/token metadata (Bug #2).
  - Silently swallows ``ValueError`` on EU decimals (``EUR 1.250,50``),
    accounting parentheses credits (``($120.00)``), and ``"N/A"`` cells (Bug #1).
- v2 (``strict_mode=True``, ``compact=True``):
  - Returns a compact table of line items.
  - Strictly parses EU/US decimals, currency symbols, and accounting credits
    using ``Decimal`` arithmetic within ``+-0.01`` tolerance.
  - Flags ``"N/A"``/unreadable cells with ``needs_human_review=True``.
  - Raises ``InvoiceParseError`` on truly malformed inputs so Sentry records
    an error span and exception event.
"""

from __future__ import annotations

import copy
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from google.genai import types

from .fixtures import get_case

TOLERANCE = Decimal("0.01")
UNREADABLE_TOKENS = frozenset({"", "n/a", "na", "---", "--", "?", "unreadable", "null", "none"})
_CURRENCY_RE = re.compile(r"(?i)\b(?:USD|EUR|PHP|GBP|JPY)\b|[$€₱£¥]")
_AMBIGUOUS_SLASH_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_WORKING_STATE: dict[str, dict[str, Any]] = {}


class InvoiceParseError(ValueError):
    """Raised when strict parsing encounters a truly malformed invoice value."""


def reset_case_state(case_id: str | None = None) -> None:
    """Reset working copy state for one case or all cases."""
    if case_id is None:
        _WORKING_STATE.clear()
    else:
        _WORKING_STATE.pop(case_id, None)


def _get_working_case(case_id: str) -> dict[str, Any]:
    if case_id not in _WORKING_STATE:
        _WORKING_STATE[case_id] = get_case(case_id)
    return _WORKING_STATE[case_id]


def inject_malformed_value(case_id: str, row_index: int, field: str, value: str) -> None:
    """Inject a corrupted value into the working copy (used by tests/error probes)."""
    case = _get_working_case(case_id)
    if not 0 <= row_index < len(case["rows"]):
        raise IndexError(f"row_index {row_index} out of range for {case_id}")
    if field not in {"qty", "unit_price", "line_total"}:
        raise ValueError(f"Unsupported field {field!r}")
    case["rows"][row_index][field] = value


def is_unreadable_token(raw: str) -> bool:
    """Return True if a raw cell represents a missing/unreadable OCR placeholder."""
    return raw.strip().lower() in UNREADABLE_TOKENS


def parse_money(raw: str, locale_hint: str = "auto") -> Decimal:
    """Parse USD/EUR/PHP, EU comma-decimal, and accounting-parens values to Decimal.

    Examples:
        ``"EUR 1.250,50"`` -> ``Decimal("1250.50")``
        ``"($120.00)"``    -> ``Decimal("-120.00")``
        ``"PHP 2,500.00"`` -> ``Decimal("2500.00")``

    Raises:
        InvoiceParseError: If ``raw`` is empty, unreadable, or malformed.
    """
    if not isinstance(raw, str):
        raise InvoiceParseError(f"Expected string currency value, got {type(raw).__name__}")

    text = raw.strip()
    if is_unreadable_token(text):
        raise InvoiceParseError(f"Unreadable currency cell: {raw!r}")

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    text = _CURRENCY_RE.sub("", text).replace(" ", "").replace("\u00a0", "")
    if text.startswith("-"):
        negative = True
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]

    if not text or not re.fullmatch(r"[0-9.,]+", text):
        raise InvoiceParseError(f"Malformed currency value: {raw!r}")

    has_dot = "." in text
    has_comma = "," in text

    if has_dot and has_comma:
        # The rightmost separator is the decimal marker.
        if text.rfind(",") > text.rfind("."):
            normalized = text.replace(".", "").replace(",", ".")
        else:
            normalized = text.replace(",", "")
    elif has_comma:
        parts = text.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = text.replace(",", ".")
        elif locale_hint.lower().startswith(("de", "fr", "es", "it", "nl", "eu")) and len(parts) == 2:
            normalized = text.replace(",", ".")
        elif all(len(p) == 3 for p in parts[1:]):
            normalized = text.replace(",", "")
        else:
            raise InvoiceParseError(f"Ambiguous comma placement in currency value: {raw!r}")
    elif has_dot:
        parts = text.split(".")
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]):
            normalized = text.replace(".", "")
        elif len(parts) == 2:
            normalized = text
        else:
            raise InvoiceParseError(f"Ambiguous dot placement in currency value: {raw!r}")
    else:
        normalized = text

    try:
        amount = Decimal(normalized)
    except InvalidOperation as exc:
        raise InvoiceParseError(f"Invalid decimal conversion for {raw!r}") from exc

    if negative:
        amount = -amount
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _naive_parse_v1(raw: str) -> float:
    """Authentic buggy v1 parser: strips only ``$`` and ``,`` then calls ``float()``."""
    return float(raw.strip().replace("$", "").replace(",", ""))


def list_invoice_rows(case_id: str, compact: bool = False) -> dict[str, Any]:
    """List invoice rows either in full raw OCR format (v1) or compact table format (v2)."""
    case = _get_working_case(case_id)
    if compact:
        compact_rows = [
            {
                "row": r["row_index"],
                "desc": r["description"],
                "qty": r["qty"],
                "unit": r["unit_price"],
                "total": r["line_total"],
                "conf": r["ocr_confidence"],
            }
            for r in case["rows"]
        ]
        return {
            "case_id": case["case_id"],
            "invoice_number": case["invoice_number"],
            "invoice_date": case["invoice_date"],
            "currency": case["currency"],
            "row_count": len(compact_rows),
            "stated_subtotal": case["stated_subtotal"],
            "tax_rate": case["tax_rate"],
            "stated_tax": case["stated_tax"],
            "stated_total": case["stated_total"],
            "compact": True,
            "rows": compact_rows,
        }

    # Bloated v1 dump includes full OCR token bounding boxes and preprocessing logs.
    return {
        "case_id": case["case_id"],
        "vendor": case["vendor"],
        "invoice_number": case["invoice_number"],
        "invoice_date": case["invoice_date"],
        "currency": case["currency"],
        "locale_hint": case["locale_hint"],
        "row_count": len(case["rows"]),
        "stated_subtotal": case["stated_subtotal"],
        "tax_rate": case["tax_rate"],
        "stated_tax": case["stated_tax"],
        "stated_total": case["stated_total"],
        "compact": False,
        "rows": copy.deepcopy(case["rows"]),
    }


def inspect_ocr_row(case_id: str, row_index: int) -> dict[str, Any]:
    """Inspect OCR text, confidence, and layout metadata for a single invoice row."""
    case = _get_working_case(case_id)
    if not 0 <= row_index < len(case["rows"]):
        raise IndexError(f"row_index {row_index} out of range (0..{len(case['rows']) - 1})")
    row = copy.deepcopy(case["rows"][row_index])
    return {
        "case_id": case["case_id"],
        "row_index": row_index,
        "description": row["description"],
        "qty": row["qty"],
        "unit_price": row["unit_price"],
        "line_total": row["line_total"],
        "ocr_confidence": row["ocr_confidence"],
        "raw_ocr_text": row["raw_ocr_text"],
        "ocr_metadata": row["ocr_metadata"],
        "note": row.get("note"),
    }


def _parse_qty_strict(raw: str, row_index: int) -> Decimal:
    try:
        qty = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise InvoiceParseError(f"Malformed quantity on row {row_index}: {raw!r}") from exc
    if qty < 0:
        raise InvoiceParseError(f"Negative quantity on row {row_index}: {raw!r}")
    return qty


def _verify_v1_lenient(case: dict[str, Any]) -> dict[str, Any]:
    """Bug #1: Silently catches ValueError and skips EU decimals, parens credits, and N/A."""
    discrepancies: list[dict[str, Any]] = []
    parsed_total = 0.0
    parsed_rows = 0

    for row in case["rows"]:
        try:
            qty = float(row["qty"])
            unit = _naive_parse_v1(row["unit_price"])
            line = _naive_parse_v1(row["line_total"])
        except ValueError:
            # Authentic silent failure: row is dropped with zero warning!
            continue
        parsed_rows += 1
        parsed_total += line
        expected_line = round(qty * unit, 2)
        if abs(expected_line - line) > 0.01:
            discrepancies.append(
                {
                    "code": "ROW_MATH_MISMATCH",
                    "row_index": row["row_index"],
                    "expected": f"{expected_line:.2f}",
                    "actual": f"{line:.2f}",
                    "diff": f"{line - expected_line:+.2f}",
                }
            )

    try:
        stated_subtotal = _naive_parse_v1(case["stated_subtotal"])
        if parsed_rows == len(case["rows"]) and abs(parsed_total - stated_subtotal) > 0.01:
            discrepancies.append(
                {
                    "code": "SUBTOTAL_MISMATCH",
                    "expected": f"{parsed_total:.2f}",
                    "actual": f"{stated_subtotal:.2f}",
                    "diff": f"{stated_subtotal - parsed_total:+.2f}",
                }
            )
    except ValueError:
        pass

    try:
        tax_rate = float(case["tax_rate"])
        stated_subtotal = _naive_parse_v1(case["stated_subtotal"])
        stated_tax = _naive_parse_v1(case["stated_tax"])
        expected_tax = round(stated_subtotal * tax_rate, 2)
        if abs(expected_tax - stated_tax) > 0.01:
            discrepancies.append(
                {
                    "code": "TAX_MISMATCH",
                    "expected": f"{expected_tax:.2f}",
                    "actual": f"{stated_tax:.2f}",
                    "diff": f"{stated_tax - expected_tax:+.2f}",
                }
            )
    except ValueError:
        pass

    verdict = "DISCREPANCIES_FOUND" if discrepancies else "CLEAN"
    return {
        "case_id": case["case_id"],
        "status": "ok",
        "strict_mode": False,
        "verdict": verdict,
        "needs_human_review": False,
        "rows_parsed": parsed_rows,
        "discrepancies": discrepancies,
    }


def _verify_v2_strict(case: dict[str, Any]) -> dict[str, Any]:
    """Strict deterministic Decimal cross-footing with escalation and hard parse errors."""
    locale = case.get("locale_hint", "auto")
    discrepancies: list[dict[str, Any]] = []
    needs_human_review = False
    line_sum = Decimal("0.00")
    unreadable_rows = 0

    # Date ambiguity check (e.g. DD/MM/YYYY like 05/09/2026)
    invoice_date = str(case.get("invoice_date", "")).strip()
    if invoice_date and not _ISO_DATE_RE.match(invoice_date):
        match = _AMBIGUOUS_SLASH_DATE_RE.match(invoice_date)
        if match:
            part_a, part_b = int(match.group(1)), int(match.group(2))
            if part_a <= 12 and part_b <= 12 and part_a != part_b:
                discrepancies.append(
                    {
                        "code": "AMBIGUOUS_DATE_FORMAT",
                        "field": "invoice_date",
                        "actual": invoice_date,
                        "message": "Non-ISO slash date is ambiguous between DD/MM/YYYY and MM/DD/YYYY",
                    }
                )
            else:
                discrepancies.append(
                    {
                        "code": "NON_ISO_DATE_FORMAT",
                        "field": "invoice_date",
                        "actual": invoice_date,
                        "message": "Invoice date is not normalized to ISO YYYY-MM-DD",
                    }
                )

    for row in case["rows"]:
        idx = row["row_index"]
        raw_qty = str(row["qty"])
        raw_unit = str(row["unit_price"])
        raw_total = str(row["line_total"])

        if is_unreadable_token(raw_qty) or is_unreadable_token(raw_unit) or is_unreadable_token(raw_total):
            needs_human_review = True
            unreadable_rows += 1
            discrepancies.append(
                {
                    "code": "MISSING_OR_UNREADABLE_CELL",
                    "row_index": idx,
                    "raw_unit_price": raw_unit,
                    "raw_line_total": raw_total,
                    "ocr_confidence": row["ocr_confidence"],
                    "message": "OCR cell is missing/unreadable; escalate for human review instead of guessing",
                }
            )
            continue

        # Truly malformed cells raise InvoiceParseError so Sentry records an error span.
        qty = _parse_qty_strict(raw_qty, idx)
        unit_price = parse_money(raw_unit, locale_hint=locale)
        line_total = parse_money(raw_total, locale_hint=locale)
        line_sum += line_total

        expected_line = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        diff = line_total - expected_line
        if abs(diff) > TOLERANCE:
            discrepancies.append(
                {
                    "code": "ROW_MATH_MISMATCH",
                    "row_index": idx,
                    "expected": f"{expected_line:.2f}",
                    "actual": f"{line_total:.2f}",
                    "diff": f"{diff:+.2f}",
                }
            )

    stated_subtotal = parse_money(str(case["stated_subtotal"]), locale_hint=locale)
    tax_rate = Decimal(str(case["tax_rate"]))
    stated_tax = parse_money(str(case["stated_tax"]), locale_hint=locale)
    stated_total = parse_money(str(case["stated_total"]), locale_hint=locale)

    if unreadable_rows == 0:
        sub_diff = line_sum - stated_subtotal
        if abs(sub_diff) > TOLERANCE:
            discrepancies.append(
                {
                    "code": "SUBTOTAL_MISMATCH",
                    "expected": f"{stated_subtotal:.2f}",
                    "actual": f"{line_sum:.2f}",
                    "diff": f"{sub_diff:+.2f}",
                }
            )

    expected_tax = (stated_subtotal * tax_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    tax_diff = stated_tax - expected_tax
    if abs(tax_diff) > TOLERANCE:
        discrepancies.append(
            {
                "code": "TAX_MISMATCH",
                "expected": f"{expected_tax:.2f}",
                "actual": f"{stated_tax:.2f}",
                "diff": f"{tax_diff:+.2f}",
            }
        )

    expected_total = (stated_subtotal + stated_tax).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_diff = stated_total - expected_total
    if abs(total_diff) > TOLERANCE:
        discrepancies.append(
            {
                "code": "TOTAL_MISMATCH",
                "expected": f"{expected_total:.2f}",
                "actual": f"{stated_total:.2f}",
                "diff": f"{total_diff:+.2f}",
            }
        )

    if needs_human_review:
        verdict = "NEEDS_HUMAN_REVIEW"
        status = "needs_human_review"
    elif discrepancies:
        verdict = "DISCREPANCIES_FOUND"
        status = "discrepancies_found"
    else:
        verdict = "CLEAN"
        status = "ok"

    return {
        "case_id": case["case_id"],
        "status": status,
        "strict_mode": True,
        "verdict": verdict,
        "needs_human_review": needs_human_review,
        "currency": case["currency"],
        "rows_checked": len(case["rows"]),
        "unreadable_rows": unreadable_rows,
        "computed_line_sum": f"{line_sum:.2f}",
        "stated_subtotal": f"{stated_subtotal:.2f}",
        "expected_tax": f"{expected_tax:.2f}",
        "stated_tax": f"{stated_tax:.2f}",
        "stated_total": f"{stated_total:.2f}",
        "discrepancies": discrepancies,
    }


def parse_and_verify_invoice(case_id: str, strict_mode: bool = False) -> dict[str, Any]:
    """Parse and cross-foot invoice totals deterministically."""
    case = _get_working_case(case_id)
    if strict_mode:
        return _verify_v2_strict(case)
    return _verify_v1_lenient(case)


def apply_row_correction(
    case_id: str,
    row_index: int,
    field: str,
    new_value: str,
    reason: str,
) -> dict[str, Any]:
    """Apply a deterministic correction to one row field and re-verify strictly."""
    if field not in {"qty", "unit_price", "line_total"}:
        raise ValueError(f"Unsupported correction field {field!r}; expected qty, unit_price, or line_total")
    case = _get_working_case(case_id)
    if not 0 <= row_index < len(case["rows"]):
        raise IndexError(f"row_index {row_index} out of range (0..{len(case['rows']) - 1})")

    locale = case.get("locale_hint", "auto")
    if field == "qty":
        _parse_qty_strict(new_value, row_index)
    else:
        parse_money(new_value, locale_hint=locale)

    row = case["rows"][row_index]
    previous_value = row[field]
    row[field] = new_value
    verification = parse_and_verify_invoice(case_id, strict_mode=True)
    return {
        "case_id": case_id,
        "status": "patched",
        "row_index": row_index,
        "field": field,
        "previous_value": previous_value,
        "new_value": new_value,
        "reason": reason,
        "verification": verification,
    }


TOOL_REGISTRY = {
    "list_invoice_rows": list_invoice_rows,
    "inspect_ocr_row": inspect_ocr_row,
    "parse_and_verify_invoice": parse_and_verify_invoice,
    "apply_row_correction": apply_row_correction,
}


def dispatch_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Invoke a registered InvoiceGuard tool by name with keyword arguments."""
    if name not in TOOL_REGISTRY:
        raise KeyError(f"Unknown tool {name!r}")
    return TOOL_REGISTRY[name](**args)


def get_genai_tool_declarations(strict_default: bool = True) -> list[types.Tool]:
    """Build verified ``google-genai`` FunctionDeclaration tool specs."""
    strict_desc = (
        "Use strict_mode=True for EU decimals, accounting parens, date checks, and escalation."
        if strict_default
        else "Boolean strict_mode toggle (default False in v1)."
    )
    compact_desc = (
        "Use compact=True to avoid verbose OCR bounding-box bloat."
        if strict_default
        else "Boolean compact toggle (default False in v1)."
    )
    declarations = [
        types.FunctionDeclaration(
            name="list_invoice_rows",
            description="Return invoice header metadata and line items for a synthetic case_id.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "compact": {"type": "boolean", "description": compact_desc},
                },
                "required": ["case_id"],
            },
        ),
        types.FunctionDeclaration(
            name="inspect_ocr_row",
            description="Return detailed OCR evidence for a single row_index.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "row_index": {"type": "integer"},
                },
                "required": ["case_id", "row_index"],
            },
        ),
        types.FunctionDeclaration(
            name="parse_and_verify_invoice",
            description="Deterministically parse amounts and verify row, subtotal, tax, total, and date checks.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "strict_mode": {"type": "boolean", "description": strict_desc},
                },
                "required": ["case_id"],
            },
        ),
        types.FunctionDeclaration(
            name="apply_row_correction",
            description="Patch a single row field (qty, unit_price, or line_total) and re-verify strictly.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "row_index": {"type": "integer"},
                    "field": {"type": "string", "enum": ["qty", "unit_price", "line_total"]},
                    "new_value": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["case_id", "row_index", "field", "new_value", "reason"],
            },
        ),
    ]
    return [types.Tool(function_declarations=declarations)]
