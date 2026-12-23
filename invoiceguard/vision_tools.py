"""Multimodal Vision-OCR tools and strict Decimal verifier for InvoiceGuard.

Tools never read ``oracle_sealed.json``. All image inspection, deskewing,
contrast enhancement, and region cropping use pure Pillow. Numeric checks use
strict ``Decimal`` parsing and raise ``SchemaValidationError`` on malformed or
ambiguous inputs so Sentry records authentic ``SpanStatus.ERROR`` tool spans.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from google.genai import types
from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps, ImageStat

from .scan_renderer import SCANS_DIR, get_scan_public_meta

TOLERANCE = Decimal("0.01")
VALID_REGIONS = frozenset({"full_deskewed", "line_items", "totals"})
VALID_VERDICTS = frozenset({"CLEAN", "DISCREPANCIES_FOUND", "NEEDS_HUMAN_REVIEW"})
UNREADABLE_TOKENS = frozenset({"", "n/a", "na", "---", "--", "?", "unreadable", "null", "none"})
_CURRENCY_RE = re.compile(r"(?i)\b(?:USD|EUR|PHP|GBP|JPY)\b|[$€₱£¥]")
_CROP_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_NUMBER_CORE_RE = re.compile(r"^[0-9.,]+$")


class SchemaValidationError(ValueError):
    """Raised when a Vision tool receives malformed, missing, or invalid schema fields."""


def _crops_dir(scans_dir: Path | None = None) -> Path:
    base = Path(scans_dir) if scans_dir is not None else SCANS_DIR
    crops = base / "crops"
    crops.mkdir(parents=True, exist_ok=True)
    return crops


def _is_unreadable_token(raw: str) -> bool:
    return raw.strip().lower() in UNREADABLE_TOKENS


def _parse_strict_decimal(
    raw: Any,
    currency_locale: str = "auto",
    *,
    field_name: str = "amount",
) -> Decimal:
    """Strictly parse US (1,250.50), EU (1.250,50), and accounting parens (($120.00)).

    Raises ``SchemaValidationError`` on ``bool``, ``None``, ``NaN``, ``Inf``,
    empty/unreadable strings, or ambiguous/malformed separators.
    """
    if isinstance(raw, bool) or raw is None:
        raise SchemaValidationError(f"Field {field_name!r} must be a numeric value or string, got {type(raw).__name__}")

    if isinstance(raw, (int, float, Decimal)):
        if isinstance(raw, float) and (math.isnan(raw) or math.isinf(raw)):
            raise SchemaValidationError(f"Field {field_name!r} cannot be NaN or Inf: {raw!r}")
        if isinstance(raw, Decimal) and not raw.is_finite():
            raise SchemaValidationError(f"Field {field_name!r} must be finite: {raw!r}")
        return Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if not isinstance(raw, str):
        raise SchemaValidationError(f"Unsupported type for {field_name!r}: {type(raw).__name__}")

    text = raw.strip()
    if _is_unreadable_token(text):
        raise SchemaValidationError(
            f"Unreadable value for {field_name!r}: {raw!r}. "
            "Mark unreadable rows with unreadable=true or list header fields in unreadable_fields."
        )

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    elif "(" in text or ")" in text:
        raise SchemaValidationError(f"Unbalanced parentheses in {field_name!r}: {raw!r}")

    text = _CURRENCY_RE.sub("", text).replace(" ", "").replace("\u00a0", "")
    if text.startswith("-"):
        if negative:
            raise SchemaValidationError(f"Double negative sign in {field_name!r}: {raw!r}")
        negative = True
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]

    if not text or not _NUMBER_CORE_RE.fullmatch(text):
        raise SchemaValidationError(f"Malformed numeric value for {field_name!r}: {raw!r}")

    if text.startswith((".", ",")) or text.endswith((".", ",")):
        raise SchemaValidationError(f"Leading/trailing separator in {field_name!r}: {raw!r}")

    has_dot = "." in text
    has_comma = "," in text
    loc = currency_locale.strip().lower()
    is_eu = loc in {"eu", "europe", "eur"} or loc.startswith(("de", "fr", "es", "it", "nl", "pt"))

    if has_dot and has_comma:
        last_comma = text.rfind(",")
        last_dot = text.rfind(".")
        if last_comma > last_dot:
            # EU style: 1.250,50 -> 1250.50
            int_part, frac_part = text.split(",", 1)
            if "," in frac_part or len(frac_part) not in (1, 2):
                raise SchemaValidationError(f"Invalid EU decimal format for {field_name!r}: {raw!r}")
            groups = int_part.split(".")
            if len(groups) > 1 and not all(len(g) == 3 for g in groups[1:]):
                raise SchemaValidationError(f"Invalid EU thousands grouping for {field_name!r}: {raw!r}")
            normalized = text.replace(".", "").replace(",", ".")
        else:
            # US style: 1,250.50 -> 1250.50
            int_part, frac_part = text.split(".", 1)
            if "." in frac_part or len(frac_part) not in (1, 2):
                raise SchemaValidationError(f"Invalid US decimal format for {field_name!r}: {raw!r}")
            groups = int_part.split(",")
            if len(groups) > 1 and not all(len(g) == 3 for g in groups[1:]):
                raise SchemaValidationError(f"Invalid US thousands grouping for {field_name!r}: {raw!r}")
            normalized = text.replace(",", "")
    elif has_comma:
        parts = text.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = text.replace(",", ".")
        elif all(len(p) == 3 for p in parts[1:]) and not is_eu:
            normalized = text.replace(",", "")
        elif is_eu and len(parts) == 2 and len(parts[1]) <= 3:
            normalized = text.replace(",", ".")
        else:
            raise SchemaValidationError(f"Ambiguous comma placement in {field_name!r}: {raw!r}")
    elif has_dot:
        parts = text.split(".")
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]):
            normalized = text.replace(".", "")
        elif len(parts) == 2:
            if is_eu and len(parts[1]) == 3:
                normalized = text.replace(".", "")
            elif len(parts[1]) in (1, 2, 3):
                normalized = text
            else:
                raise SchemaValidationError(f"Ambiguous decimal precision in {field_name!r}: {raw!r}")
        else:
            raise SchemaValidationError(f"Malformed dot placement in {field_name!r}: {raw!r}")
    else:
        normalized = text

    try:
        amount = Decimal(normalized)
    except InvalidOperation as exc:
        raise SchemaValidationError(f"Invalid decimal conversion for {field_name!r}: {raw!r}") from exc

    if negative:
        amount = -amount
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _parse_qty_strict(raw: Any, row_idx: int) -> Decimal:
    if isinstance(raw, bool) or raw is None:
        raise SchemaValidationError(f"Row {row_idx} qty must be numeric, got {type(raw).__name__}")
    text = str(raw).strip()
    if _is_unreadable_token(text):
        raise SchemaValidationError(f"Row {row_idx} qty is unreadable: {raw!r}; set unreadable=true if smudged")
    try:
        qty = Decimal(text)
    except InvalidOperation as exc:
        raise SchemaValidationError(f"Malformed qty on row {row_idx}: {raw!r}") from exc
    if not qty.is_finite() or qty < 0:
        raise SchemaValidationError(f"Invalid qty on row {row_idx}: {raw!r}")
    return qty


def _parse_tax_rate_optional(raw: Any) -> Decimal | None:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    if isinstance(raw, bool):
        raise SchemaValidationError(f"Invalid tax_rate type: {type(raw).__name__}")
    if isinstance(raw, (int, float, Decimal)):
        rate = Decimal(str(raw))
    elif isinstance(raw, str):
        text = raw.strip().replace(",", ".")
        is_pct = text.endswith("%")
        if is_pct:
            text = text[:-1].strip()
        try:
            rate = Decimal(text)
        except InvalidOperation as exc:
            raise SchemaValidationError(f"Malformed tax_rate: {raw!r}") from exc
        if is_pct:
            rate = rate / Decimal("100")
    else:
        raise SchemaValidationError(f"Unsupported tax_rate type: {type(raw).__name__}")
    if not rate.is_finite() or rate < 0 or rate > Decimal("1"):
        raise SchemaValidationError(f"tax_rate must be between 0 and 1 (or 0%-100%): {raw!r}")
    return rate


def _row_projection_energy(gray_img: Image.Image) -> float:
    """Measure horizontal line sharpness via squared first differences of row means."""
    w, h = gray_img.size
    raw = gray_img.tobytes()
    row_means = [
        sum(raw[y * w : (y + 1) * w]) / w
        for y in range(h)
    ]
    return sum((row_means[y + 1] - row_means[y]) ** 2 for y in range(h - 1))


def _estimate_skew_deg(gray: Image.Image) -> float:
    """Estimate skew angle (CCW degrees as applied by Pillow rotate) using pure Pillow.

    High-pass filtering removes coffee stains, uneven illumination, and smooth
    backgrounds so dark text lines and horizontal table rules dominate the
    projection energy peak.
    """
    small_w = 220
    small_h = max(1, int(round(gray.height * (small_w / gray.width))))
    small = gray.resize((small_w, small_h), Image.Resampling.BILINEAR)

    blurred = small.filter(ImageFilter.BoxBlur(5))
    highpass = ImageChops.subtract(blurred, small)
    # Keep only strong text/table-rule strokes (suppress faint paper grain & noise)
    mask = highpass.point(lambda p: 255 if p >= 14 else 0)

    # Trim outer border ring where scanner vignette sits
    def score_angle(deskew_rot: float) -> float:
        rotated = mask.rotate(deskew_rot, resample=Image.BILINEAR, fillcolor=0)
        # Focus on interior band to avoid rotated corner clipping noise
        mx = int(small_w * 0.12)
        my = int(small_h * 0.12)
        inner = rotated.crop((mx, my, small_w - mx, small_h - my))
        return _row_projection_energy(inner)

    # Coarse sweep: test deskew rotation in [-20, +20] deg, step 1.0
    best_rot = 0.0
    best_score = -1.0
    for angle in range(-20, 21):
        sc = score_angle(float(angle))
        if sc > best_score:
            best_score = sc
            best_rot = float(angle)

    # Fine sweep around peak: step 0.25 deg
    fine_best = best_rot
    for step in range(-8, 9):
        candidate = best_rot + step * 0.25
        sc = score_angle(candidate)
        if sc > best_score:
            best_score = sc
            fine_best = candidate

    # If deskew_rot aligns the text horizontally, original CCW skew was -deskew_rot
    return round(-fine_best, 2)


def _detect_page_bbox(deskewed_rgb: Image.Image) -> tuple[int, int, int, int]:
    """Detect the document sheet bounding box inside a deskewed flatbed scan."""
    w, h = deskewed_rgb.size
    gray = deskewed_rgb.convert("L")
    # Anchor threshold to interior paper brightness (immune to outer bed vignettes)
    interior = gray.crop((int(w * 0.28), int(h * 0.28), int(w * 0.72), int(h * 0.72)))
    paper_ref = float(ImageStat.Stat(interior).median[0])
    thresh = max(175.0, paper_ref - 28.0)

    # Binary mask of pixels matching paper sheet brightness
    small = gray.resize((w // 4, h // 4), Image.Resampling.BILINEAR)
    sw, sh = small.size
    raw = small.tobytes()
    col_counts = [0] * sw
    row_counts = [0] * sh
    for y in range(sh):
        row_slice = raw[y * sw : (y + 1) * sw]
        cnt = 0
        for x, p in enumerate(row_slice):
            if p >= thresh:
                col_counts[x] += 1
                cnt += 1
        row_counts[y] = cnt

    min_col = max(8, int(sh * 0.25))
    min_row = max(8, int(sw * 0.25))
    xs = [x for x, c in enumerate(col_counts) if c >= min_col]
    ys = [y for y, c in enumerate(row_counts) if c >= min_row]

    if not xs or not ys:
        # Safe fallback to central sheet area
        return (int(w * 0.10), int(h * 0.10), int(w * 0.90), int(h * 0.90))

    pad = 10
    x0 = max(0, xs[0] * 4 - pad)
    y0 = max(0, ys[0] * 4 - pad)
    x1 = min(w, (xs[-1] + 1) * 4 + pad)
    y1 = min(h, (ys[-1] + 1) * 4 + pad)

    if (x1 - x0) < int(w * 0.45) or (y1 - y0) < int(h * 0.45):
        return (int(w * 0.10), int(h * 0.10), int(w * 0.90), int(h * 0.90))
    return (x0, y0, x1, y1)


def _compute_region_boxes(page_bbox: tuple[int, int, int, int]) -> dict[str, list[int]]:
    x0, y0, x1, y1 = page_bbox
    pw = x1 - x0
    ph = y1 - y0
    return {
        "full_deskewed": [x0, y0, x1, y1],
        "line_items": [
            x0,
            y0 + int(ph * 0.20),
            x1,
            y0 + int(ph * 0.70),
        ],
        "totals": [
            x0 + int(pw * 0.12),
            y0 + int(ph * 0.58),
            x1,
            y0 + int(ph * 0.94),
        ],
    }


def _angle_slug(angle_deg: float) -> str:
    sign = "m" if angle_deg < 0 else "p"
    mag = f"{abs(angle_deg):.1f}".replace(".", "d")
    return f"{sign}{mag}"


def inspect_scan_quality(scan_id: str, scans_dir: Path | None = None) -> dict[str, Any]:
    """Inspect real pixel statistics, skew estimate, and crop boxes for a scan.

    Reads public metadata via ``get_scan_public_meta`` only — never touches
    ``oracle_sealed.json``.
    """
    meta = get_scan_public_meta(scan_id, scans_dir=scans_dir)
    with Image.open(meta["png_path"]) as img:
        rgb = img.convert("RGB")
        gray = rgb.convert("L")
        stat = ImageStat.Stat(gray)
        mean_brightness = round(float(stat.mean[0]), 2)
        contrast_std = round(float(stat.stddev[0]), 2)
        estimated_skew = _estimate_skew_deg(gray)
        recommended_rotation = round(-estimated_skew, 2)

        # Estimate interior sheet contrast as well (separates dark flatbed from faded paper)
        w, h = gray.size
        interior = gray.crop((int(w * 0.22), int(h * 0.22), int(w * 0.78), int(h * 0.78)))
        int_stat = ImageStat.Stat(interior)
        interior_brightness = round(float(int_stat.mean[0]), 2)
        interior_contrast = round(float(int_stat.stddev[0]), 2)

        # Detect sheet box on preview-deskewed image
        corners = [
            rgb.crop((0, 0, 20, 20)).getpixel((10, 10)),
            rgb.crop((w - 20, 0, w, 20)).getpixel((10, 10)),
        ]
        fill_rgb = tuple(int((corners[0][i] + corners[1][i]) / 2) for i in range(3))
        preview = rgb.rotate(recommended_rotation, resample=Image.BILINEAR, fillcolor=fill_rgb) if abs(recommended_rotation) > 0.2 else rgb
        page_bbox = _detect_page_bbox(preview)
        crop_boxes = _compute_region_boxes(page_bbox)

    is_low_contrast = interior_contrast < 31.0
    is_skewed = abs(estimated_skew) >= 4.0
    warnings: list[str] = []
    if is_skewed:
        warnings.append(f"significant_skew_{estimated_skew:+.1f}deg")
    if is_low_contrast:
        warnings.append("low_interior_contrast_faded")
    if meta["dpi"] < 200:
        warnings.append(f"low_dpi_{meta['dpi']}")

    return {
        "scan_id": scan_id,
        "width": int(meta["width"]),
        "height": int(meta["height"]),
        "dpi": int(meta["dpi"]),
        "mean_brightness": mean_brightness,
        "contrast_std": contrast_std,
        "interior_brightness": interior_brightness,
        "interior_contrast": interior_contrast,
        "estimated_skew_deg": estimated_skew,
        "recommended_rotation_deg": recommended_rotation,
        "is_skewed": is_skewed,
        "is_low_contrast": is_low_contrast,
        "crop_boxes": crop_boxes,
        "quality_warnings": warnings,
        "tool_outcome": "ok",
    }


def deskew_and_crop_region(
    scan_id: str,
    angle_deg: float,
    region: str,
    scans_dir: Path | None = None,
) -> dict[str, Any]:
    """Rotate, enhance contrast, crop a target invoice region, and save PNG to ``scans/crops/``."""
    if region not in VALID_REGIONS:
        raise SchemaValidationError(
            f"Invalid region {region!r}; expected one of {sorted(VALID_REGIONS)}"
        )
    if isinstance(angle_deg, bool) or not isinstance(angle_deg, (int, float)):
        raise SchemaValidationError(f"angle_deg must be a number, got {type(angle_deg).__name__}")
    if not math.isfinite(float(angle_deg)) or abs(float(angle_deg)) > 45.0:
        raise SchemaValidationError(f"angle_deg must be finite within [-45, 45], got {angle_deg!r}")

    meta = get_scan_public_meta(scan_id, scans_dir=scans_dir)
    angle = float(angle_deg)
    with Image.open(meta["png_path"]) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        c0 = rgb.getpixel((10, 10))
        c1 = rgb.getpixel((w - 11, 10))
        fill_rgb = tuple(int((c0[i] + c1[i]) / 2) for i in range(3))

        if abs(angle) > 0.05:
            deskewed = rgb.rotate(angle, resample=Image.BICUBIC, fillcolor=fill_rgb)
        else:
            deskewed = rgb.copy()

        page_bbox = _detect_page_bbox(deskewed)
        boxes = _compute_region_boxes(page_bbox)
        bx0, by0, bx1, by1 = boxes[region]
        cropped = deskewed.crop((bx0, by0, bx1, by1))

        # Adaptive readability enhancement (gentle enough to preserve ink blots!)
        enhanced = ImageOps.autocontrast(cropped, cutoff=0.5)
        enhanced = ImageEnhance.Contrast(enhanced).enhance(1.18)
        enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.35)

        crops_path = _crops_dir(scans_dir)
        crop_id = f"{scan_id}_{region}_{_angle_slug(angle)}"
        out_path = (crops_path / f"{crop_id}.png").resolve()
        enhanced.save(out_path, format="PNG")
        width, height = enhanced.size

    byte_size = out_path.stat().st_size
    return {
        "crop_id": crop_id,
        "crop_path": str(out_path),
        "region": region,
        "angle_deg": round(angle, 2),
        "width": width,
        "height": height,
        "byte_size": byte_size,
        "tool_outcome": "ok",
    }


def load_crop_bytes(crop_id: str, scans_dir: Path | None = None) -> bytes:
    """Safely load PNG bytes for a previously saved crop ID (path-traversal safe)."""
    if not isinstance(crop_id, str) or not _CROP_ID_RE.fullmatch(crop_id):
        raise SchemaValidationError(f"Invalid crop_id {crop_id!r}")
    crops_root = _crops_dir(scans_dir).resolve()
    target = (crops_root / f"{crop_id}.png").resolve()
    if target.parent != crops_root:
        raise SchemaValidationError(f"Invalid crop_id path escape: {crop_id!r}")
    if not target.is_file():
        raise FileNotFoundError(f"Crop PNG not found for crop_id {crop_id!r}: {target}")
    return target.read_bytes()


def cross_foot_verify(
    scan_id: str,
    rows: list[dict[str, Any]],
    stated_subtotal: str | float,
    stated_tax: str | float,
    stated_total: str | float,
    currency_locale: str = "auto",
    tax_rate: str | float | None = None,
    unreadable_fields: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically verify row math, subtotal, optional tax rate, and total with Decimal.

    Raises ``SchemaValidationError`` if ``rows`` is empty or any required numeric
    field is malformed/ambiguous without explicit ``unreadable: true`` (or listed
    in ``unreadable_fields`` for header totals).
    """
    if not isinstance(scan_id, str) or not scan_id.strip():
        raise SchemaValidationError("scan_id must be a non-empty string")
    if not isinstance(rows, list) or len(rows) == 0:
        raise SchemaValidationError("rows must be a non-empty list of line item objects")

    loc = str(currency_locale or "auto").strip()
    unreadable_hdr = {str(f).strip().lower() for f in (unreadable_fields or [])}
    if not isinstance(unreadable_fields, (type(None), list)):
        raise SchemaValidationError("unreadable_fields must be a list of strings when provided")

    parsed_tax_rate = _parse_tax_rate_optional(tax_rate)

    discrepancies: list[dict[str, Any]] = []
    discrepancy_codes: list[str] = []
    needs_human_review = False
    unreadable_rows = 0
    line_sum = Decimal("0.00")

    def _add_disc(code: str, payload: dict[str, Any]) -> None:
        discrepancies.append({"code": code, **payload})
        if code not in discrepancy_codes:
            discrepancy_codes.append(code)

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise SchemaValidationError(f"Row {idx} must be an object/dict, got {type(row).__name__}")
        row_label = row.get("row_index", idx)

        if row.get("unreadable") is True:
            needs_human_review = True
            unreadable_rows += 1
            _add_disc(
                "MISSING_OR_UNREADABLE_CELL",
                {
                    "row_index": row_label,
                    "message": str(row.get("unreadable_reason") or "Cell flagged unreadable/smudged; escalate to human review"),
                },
            )
            continue

        for req_key in ("qty", "unit_price", "line_total"):
            if req_key not in row:
                raise SchemaValidationError(
                    f"Row {row_label} missing required field {req_key!r}. "
                    "Provide qty, unit_price, and line_total, or set unreadable=true."
                )

        qty = _parse_qty_strict(row["qty"], idx)
        unit_price = _parse_strict_decimal(row["unit_price"], loc, field_name=f"rows[{idx}].unit_price")
        line_total = _parse_strict_decimal(row["line_total"], loc, field_name=f"rows[{idx}].line_total")
        line_sum += line_total

        expected_line = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        diff = line_total - expected_line
        if abs(diff) > TOLERANCE:
            _add_disc(
                "ROW_MATH_MISMATCH",
                {
                    "row_index": row_label,
                    "description": str(row.get("description", "")),
                    "expected": f"{expected_line:.2f}",
                    "actual": f"{line_total:.2f}",
                    "diff": f"{diff:+.2f}",
                },
            )

    subtotal_unreadable = "stated_subtotal" in unreadable_hdr or "subtotal" in unreadable_hdr
    tax_unreadable = "stated_tax" in unreadable_hdr or "tax" in unreadable_hdr
    total_unreadable = "stated_total" in unreadable_hdr or "total" in unreadable_hdr

    parsed_subtotal: Decimal | None = None
    parsed_tax: Decimal | None = None
    parsed_total: Decimal | None = None

    if subtotal_unreadable:
        needs_human_review = True
        _add_disc("MISSING_OR_UNREADABLE_CELL", {"field": "stated_subtotal", "message": "Stated subtotal unreadable"})
    else:
        parsed_subtotal = _parse_strict_decimal(stated_subtotal, loc, field_name="stated_subtotal")

    if tax_unreadable:
        needs_human_review = True
        _add_disc("MISSING_OR_UNREADABLE_CELL", {"field": "stated_tax", "message": "Stated tax unreadable"})
    else:
        parsed_tax = _parse_strict_decimal(stated_tax, loc, field_name="stated_tax")

    if total_unreadable:
        needs_human_review = True
        _add_disc("MISSING_OR_UNREADABLE_CELL", {"field": "stated_total", "message": "Stated total unreadable"})
    else:
        parsed_total = _parse_strict_decimal(stated_total, loc, field_name="stated_total")

    if unreadable_rows == 0 and parsed_subtotal is not None:
        sub_diff = line_sum - parsed_subtotal
        if abs(sub_diff) > TOLERANCE:
            _add_disc(
                "SUBTOTAL_MISMATCH",
                {
                    "expected": f"{parsed_subtotal:.2f}",
                    "actual": f"{line_sum:.2f}",
                    "diff": f"{sub_diff:+.2f}",
                },
            )

    if parsed_tax_rate is not None and parsed_subtotal is not None and parsed_tax is not None:
        expected_tax = (parsed_subtotal * parsed_tax_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        tax_diff = parsed_tax - expected_tax
        if abs(tax_diff) > TOLERANCE:
            _add_disc(
                "TAX_MISMATCH",
                {
                    "expected": f"{expected_tax:.2f}",
                    "actual": f"{parsed_tax:.2f}",
                    "diff": f"{tax_diff:+.2f}",
                },
            )

    computed_total: Decimal | None = None
    if parsed_subtotal is not None and parsed_tax is not None:
        computed_total = (parsed_subtotal + parsed_tax).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if parsed_total is not None:
            tot_diff = parsed_total - computed_total
            if abs(tot_diff) > TOLERANCE:
                _add_disc(
                    "TOTAL_MISMATCH",
                    {
                        "expected": f"{computed_total:.2f}",
                        "actual": f"{parsed_total:.2f}",
                        "diff": f"{tot_diff:+.2f}",
                    },
                )

    if needs_human_review:
        status = "needs_human_review"
        verdict = "NEEDS_HUMAN_REVIEW"
        tool_outcome = "escalated"
    elif discrepancies:
        status = "discrepancies_found"
        verdict = "DISCREPANCIES_FOUND"
        tool_outcome = "math_mismatch"
    else:
        status = "ok"
        verdict = "CLEAN"
        tool_outcome = "ok"

    return {
        "scan_id": scan_id,
        "status": status,
        "verdict": verdict,
        "discrepancies": discrepancies,
        "discrepancy_codes": discrepancy_codes,
        "computed_subtotal": f"{line_sum:.2f}",
        "computed_total": f"{computed_total:.2f}" if computed_total is not None else None,
        "needs_human_review": needs_human_review,
        "rows_checked": len(rows),
        "unreadable_rows": unreadable_rows,
        "tool_outcome": tool_outcome,
    }


def submit_audit_verdict(
    scan_id: str,
    verdict: str,
    stated_total: str | float,
    needs_human_review: bool,
    discrepancy_codes: list[str],
    summary: str,
) -> dict[str, Any]:
    """Validate and record the agent's final audit verdict for a scanned invoice."""
    if not isinstance(scan_id, str) or not scan_id.strip():
        raise SchemaValidationError("scan_id must be a non-empty string")
    if not isinstance(verdict, str):
        raise SchemaValidationError(f"verdict must be a string, got {type(verdict).__name__}")
    norm_verdict = verdict.strip().upper()
    if norm_verdict not in VALID_VERDICTS:
        raise SchemaValidationError(
            f"Invalid verdict {verdict!r}; expected one of {sorted(VALID_VERDICTS)}"
        )
    if not isinstance(needs_human_review, bool):
        raise SchemaValidationError(
            f"needs_human_review must be a boolean, got {type(needs_human_review).__name__}"
        )
    if not isinstance(discrepancy_codes, list) or not all(isinstance(c, str) for c in discrepancy_codes):
        raise SchemaValidationError("discrepancy_codes must be a list of strings")
    if not isinstance(summary, str) or not summary.strip():
        raise SchemaValidationError("summary must be a non-empty string")

    if isinstance(stated_total, str) and _is_unreadable_token(stated_total) and needs_human_review:
        normalized_total = "UNREADABLE"
    else:
        parsed = _parse_strict_decimal(stated_total, "auto", field_name="stated_total")
        normalized_total = f"{parsed:.2f}"

    tool_outcome = (
        "escalated"
        if needs_human_review or norm_verdict == "NEEDS_HUMAN_REVIEW"
        else ("math_mismatch" if norm_verdict == "DISCREPANCIES_FOUND" else "ok")
    )

    return {
        "scan_id": scan_id.strip(),
        "verdict": norm_verdict,
        "stated_total": normalized_total,
        "needs_human_review": needs_human_review,
        "discrepancy_codes": [c.strip().upper() for c in discrepancy_codes if c.strip()],
        "summary": summary.strip(),
        "accepted": True,
        "tool_outcome": tool_outcome,
    }


VISION_TOOL_REGISTRY = {
    "inspect_scan_quality": inspect_scan_quality,
    "deskew_and_crop_region": deskew_and_crop_region,
    "cross_foot_verify": cross_foot_verify,
    "submit_audit_verdict": submit_audit_verdict,
}


def dispatch_vision_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Invoke a registered Vision-OCR tool by name with keyword arguments."""
    if name not in VISION_TOOL_REGISTRY:
        raise KeyError(f"Unknown vision tool {name!r}")
    if not isinstance(args, dict):
        raise SchemaValidationError(f"Tool arguments for {name!r} must be a dict")
    try:
        return VISION_TOOL_REGISTRY[name](**args)
    except TypeError as exc:
        raise SchemaValidationError(f"Invalid arguments for tool {name!r}: {exc}") from exc


def get_vision_tool_declarations(version: str) -> list[types.Tool]:
    """Return ``google.genai.types.Tool`` declarations for ``vision_v1`` or ``hybrid_v2``.

    - ``vision_v1``: ``submit_audit_verdict`` only (pure multimodal baseline).
    - ``hybrid_v2``: all 4 tools (``inspect_scan_quality``, ``deskew_and_crop_region``,
      ``cross_foot_verify``, ``submit_audit_verdict``).
    """
    submit_decl = types.FunctionDeclaration(
        name="submit_audit_verdict",
        description=(
            "Submit the final audit verdict for the scanned invoice. "
            "verdict must be CLEAN, DISCREPANCIES_FOUND, or NEEDS_HUMAN_REVIEW."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
                "verdict": {
                    "type": "string",
                    "enum": ["CLEAN", "DISCREPANCIES_FOUND", "NEEDS_HUMAN_REVIEW"],
                },
                "stated_total": {
                    "type": "string",
                    "description": "Printed invoice total (or 'UNREADABLE' only when needs_human_review=true).",
                },
                "needs_human_review": {"type": "boolean"},
                "discrepancy_codes": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "summary": {"type": "string"},
            },
            "required": [
                "scan_id",
                "verdict",
                "stated_total",
                "needs_human_review",
                "discrepancy_codes",
                "summary",
            ],
        },
    )

    if version == "vision_v1":
        return [types.Tool(function_declarations=[submit_decl])]

    if version != "hybrid_v2":
        raise ValueError(f"Unsupported vision tool version {version!r}; expected 'vision_v1' or 'hybrid_v2'")

    inspect_decl = types.FunctionDeclaration(
        name="inspect_scan_quality",
        description=(
            "Measure brightness, interior contrast, rough skew angle, dimensions, and "
            "recommended_rotation_deg + crop_boxes for the scanned invoice."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
            },
            "required": ["scan_id"],
        },
    )

    crop_decl = types.FunctionDeclaration(
        name="deskew_and_crop_region",
        description=(
            "Rotate the scan by angle_deg (pass recommended_rotation_deg to deskew), "
            "enhance contrast, crop a region, and return crop_id whose PNG is attached next."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
                "angle_deg": {"type": "number", "description": "CCW rotation degrees in [-45, 45]."},
                "region": {"type": "string", "enum": ["full_deskewed", "line_items", "totals"]},
            },
            "required": ["scan_id", "angle_deg", "region"],
        },
    )

    verify_decl = types.FunctionDeclaration(
        name="cross_foot_verify",
        description=(
            "Strictly verify invoice rows, subtotal, optional tax_rate, and total using Decimal math. "
            "Supports US (1,250.50), EU (1.250,50 €), and accounting parens (($120.00)/(₱120.00)). "
            "For any smudged/N/A/blotted row cell, set unreadable=true on that row object."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
                "rows": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "row_index": {"type": "integer"},
                            "description": {"type": "string"},
                            "qty": {"type": "string"},
                            "unit_price": {"type": "string"},
                            "line_total": {"type": "string"},
                            "unreadable": {"type": "boolean"},
                            "unreadable_reason": {"type": "string"},
                        },
                    },
                },
                "stated_subtotal": {"type": "string"},
                "stated_tax": {"type": "string"},
                "stated_total": {"type": "string"},
                "currency_locale": {
                    "type": "string",
                    "description": "Locale hint: 'auto', 'us', 'eu', 'en_US', 'de_DE', or 'en_PH'.",
                },
                "tax_rate": {
                    "type": "string",
                    "description": "Optional printed tax rate (e.g. '0.08' or '8.0%').",
                },
                "unreadable_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Header fields obliterated by ink blots, e.g. ['stated_total'].",
                },
            },
            "required": ["scan_id", "rows", "stated_subtotal", "stated_tax", "stated_total"],
        },
    )

    return [types.Tool(function_declarations=[inspect_decl, crop_decl, verify_decl, submit_decl])]
