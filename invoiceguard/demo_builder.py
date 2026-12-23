"""Self-contained interactive HTML trace & scan explorer generator for InvoiceGuard.

Generates a zero-dependency, offline-ready ``demo/index.html`` suitable for GitHub Pages
with side-by-side scanned invoice previews (plus deskewed/cropped regions from v2 tool
spans) and proportional Sentry SDK 3.x span waterfalls comparing:
- ``invoiceguard@1.0.0-vision`` (multimodal baseline) or legacy ``v1``
- ``invoiceguard@2.0.0-hybrid`` (deskew/crop + strict Decimal tools) or legacy ``v2``
- Optional ``invoiceguard@2.0.0-openweight-l4`` (open-weight L4 validation track)

Never reads ``oracle_sealed.json`` and emits zero external CDN/URL dependencies.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from typing import Any

FAILURE_CLASSES = (
    "clean_baseline",
    "skewed_rotated",
    "low_contrast_noise",
    "eu_decimal_locale",
    "accounting_parens_credit",
    "corrupted_missing_cell",
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _load_json_if_valid(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("cases"), list):
        return None
    return data


def _load_optional_tracks(
    traces_dir: Path,
    candidates: tuple[str, ...],
) -> dict[str, Any] | None:
    for name in candidates:
        payload = _load_json_if_valid(traces_dir / name)
        if payload is not None:
            return payload
    return None


def select_trace_tracks(traces_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, str]:
    """Select (v1, v2, openweight_l4, source_kind) following strict live-first priority.

    Priority order:
    1. Multimodal live (``latest_vision_v1_live.json`` / ``latest_hybrid_v2_live.json``)
    2. Multimodal dry-run (``latest_vision_v1_dryrun.json`` / ``latest_hybrid_v2_dryrun.json``)
    3. Legacy live (``latest_v1_live.json`` / ``latest_v2_live.json``)
    4. Legacy dry-run (``latest_v1_dryrun.json`` / ``latest_v2_dryrun.json``)
    5. Partial single-track fallback or empty state
    """
    if not traces_dir.is_dir():
        return None, None, None, "empty"

    openweight_live = _load_json_if_valid(traces_dir / "latest_openweight_l4_live.json")
    openweight_dry = _load_json_if_valid(traces_dir / "latest_openweight_l4_dryrun.json")

    tiers: tuple[tuple[str, str, str], ...] = (
        ("multimodal-live", "latest_vision_v1_live.json", "latest_hybrid_v2_live.json"),
        ("multimodal-dryrun", "latest_vision_v1_dryrun.json", "latest_hybrid_v2_dryrun.json"),
        ("legacy-live", "latest_v1_live.json", "latest_v2_live.json"),
        ("legacy-dryrun", "latest_v1_dryrun.json", "latest_v2_dryrun.json"),
    )

    for kind, v1_name, v2_name in tiers:
        v1 = _load_json_if_valid(traces_dir / v1_name)
        v2 = _load_json_if_valid(traces_dir / v2_name)
        if v1 is not None and v2 is not None:
            ow = openweight_live if openweight_live is not None else (
                openweight_dry if "dryrun" in kind else None
            )
            return v1, v2, ow, kind

    # Partial single-track fallback so judges still see whatever file exists
    v1_any = _load_optional_tracks(
        traces_dir,
        (
            "latest_vision_v1_live.json",
            "latest_vision_v1_dryrun.json",
            "latest_v1_live.json",
            "latest_v1_dryrun.json",
        ),
    )
    v2_any = _load_optional_tracks(
        traces_dir,
        (
            "latest_hybrid_v2_live.json",
            "latest_hybrid_v2_dryrun.json",
            "latest_v2_live.json",
            "latest_v2_dryrun.json",
        ),
    )
    ow_any = openweight_live if openweight_live is not None else openweight_dry
    if v1_any is not None or v2_any is not None or ow_any is not None:
        return v1_any, v2_any, ow_any, "partial"

    return None, None, None, "empty"


def _load_public_scan_manifest(scans_dir: Path) -> dict[str, dict[str, Any]]:
    """Read ONLY public scan metadata from ``manifest.json`` (never ``oracle_sealed.json``)."""
    manifest_path = scans_dir / "manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    entries: list[Any]
    if isinstance(raw, list):
        entries = raw
    elif isinstance(raw, dict) and isinstance(raw.get("scans"), list):
        entries = raw["scans"]
    elif isinstance(raw, dict):
        entries = [{"scan_id": k, **v} for k, v in raw.items() if isinstance(v, dict)]
    else:
        return {}

    public_keys = ("scan_id", "width", "height", "dpi", "vendor", "invoice_no")
    result: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        scan_id = entry.get("scan_id")
        if not isinstance(scan_id, str) or not _SAFE_ID_RE.match(scan_id):
            continue
        meta: dict[str, Any] = {}
        for key in public_keys:
            if key in entry and entry[key] is not None:
                meta[key] = entry[key]
        if (scans_dir / f"{scan_id}.png").is_file():
            meta["has_png"] = True
        result[scan_id] = meta
    return result


def _discover_crop_files(scans_dir: Path) -> list[str]:
    crops_dir = scans_dir / "crops"
    if not crops_dir.is_dir():
        return []
    found: list[str] = []
    for p in sorted(crops_dir.glob("*.png")):
        if _SAFE_ID_RE.match(p.stem):
            found.append(p.stem)
    return found


def _compute_banner_state(
    v1: dict[str, Any] | None,
    v2: dict[str, Any] | None,
    openweight: dict[str, Any] | None,
) -> tuple[str, str]:
    loaded = [t for t in (v1, v2, openweight) if t is not None]
    if not loaded:
        return (
            "banner-empty",
            "EMPTY TRACE STATE — No trace JSON files found in traces_dir. Use the loader buttons above to inspect any trace file.",
        )
    modes = [str(t.get("mode", "dry-run")) for t in loaded]
    if all(m == "live" for m in modes):
        return (
            "banner-live",
            "LIVE TRACE DATA — Recorded from real model usage and Sentry SDK 3.x instrumentation.",
        )
    if any(m == "live" for m in modes):
        return (
            "banner-dry",
            "DRY-RUN SAMPLE — Mixed live and offline dry-run tracks loaded; non-live spans use simulated estimates.",
        )
    return (
        "banner-dry",
        "DRY-RUN SAMPLE — Offline simulated tokens and timings (NOT live model or Sentry metrics). Load live JSON files to inspect real runs.",
    )


def _json_for_script(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _render_html(state: dict[str, Any], banner_class: str, banner_text: str) -> str:
    embedded = _json_for_script(state)
    title_text = html.escape("InvoiceGuard — Sentry SDK 3.x Agent Tracing Viewer")
    safe_banner = html.escape(banner_text)
    safe_banner_cls = html.escape(banner_class)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_text}</title>
<style>
  :root {{
    color-scheme: dark;
    --bg: #0c0a12;
    --surface: #14111d;
    --surface-raised: #1c1828;
    --surface-sunken: #0f0c17;
    --surface-hover: #241f35;
    --border: #2b243d;
    --border-strong: #42375c;
    --text: #f1edf9;
    --text-secondary: #c8bfe0;
    --text-muted: #9c90b8;
    --accent: #7c5dfa;
    --accent-soft: rgba(124, 93, 250, 0.16);
    --ok: #34c78a;
    --ok-soft: rgba(52, 199, 138, 0.14);
    --warn: #e0a63b;
    --warn-soft: rgba(224, 166, 59, 0.14);
    --err: #e55b65;
    --err-soft: rgba(229, 91, 101, 0.15);
    --span-agent: #7c5dfa;
    --span-chat: #58a6d6;
    --span-tool: #a88beb;
    --span-verify: #34c78a;
    --font-sans: "Segoe UI", system-ui, -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif;
    --font-mono: "Cascadia Code", "SFMono-Regular", ui-monospace, Menlo, Consolas, monospace;
    --radius: 10px;
    --radius-sm: 7px;
  }}

  * {{ box-sizing: border-box; }}
  [hidden] {{ display: none !important; }}

  ::selection {{ background: var(--accent-soft); color: var(--text); }}

  html, body {{
    margin: 0;
    padding: 0;
    overflow-x: hidden;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font-sans);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }}

  button, input, label, select {{ font: inherit; }}

  button:focus-visible,
  label.btn:focus-within,
  .span-btn:focus-visible,
  select:focus-visible {{
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }}

  /* Header */
  .topbar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 14px 20px;
    padding: 16px 24px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
  }}

  .brand {{
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }}

  .brand-mark {{
    width: 36px;
    height: 36px;
    border-radius: 8px;
    background: var(--accent-soft);
    border: 1px solid var(--border-strong);
    display: grid;
    place-items: center;
    flex-shrink: 0;
    color: #bfb0ff;
  }}

  .brand h1 {{
    margin: 0;
    font-size: 18px;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--text);
    line-height: 1.25;
  }}

  .brand-sub {{
    margin: 2px 0 0;
    font-size: 13px;
    color: var(--text-muted);
  }}

  .loader-bar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }}

  .btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    min-height: 44px;
    padding: 0 14px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--surface-raised);
    color: var(--text);
    font-size: 14px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: background-color 140ms ease, border-color 140ms ease;
  }}

  .btn:hover {{ background: var(--surface-hover); border-color: var(--accent); }}

  .btn-primary {{
    background: var(--accent);
    border-color: var(--accent);
    color: #ffffff;
  }}

  .btn-primary:hover {{ background: #6b4ce8; border-color: #6b4ce8; }}

  .btn-ghost {{
    background: transparent;
    border-color: var(--border);
    color: var(--text-secondary);
  }}

  .btn-ghost:hover {{ background: var(--surface-raised); color: var(--text); }}

  .btn input[type="file"] {{
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
  }}

  /* Mode banner */
  .banner {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 24px;
    font-size: 14px;
    font-weight: 600;
    border-bottom: 1px solid var(--border);
  }}

  .banner-dot {{
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }}

  .banner-live {{ background: var(--ok-soft); color: #6be2ae; }}
  .banner-live .banner-dot {{ background: var(--ok); }}
  .banner-dry {{ background: var(--warn-soft); color: #f0c265; }}
  .banner-dry .banner-dot {{ background: var(--warn); }}
  .banner-empty {{ background: var(--surface-raised); color: var(--text-secondary); }}
  .banner-empty .banner-dot {{ background: var(--text-muted); }}

  .notice {{
    margin: 14px 24px 0;
    padding: 10px 14px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--err);
    background: var(--err-soft);
    color: #ffb8bd;
    font-size: 14px;
    display: none;
  }}

  .notice.visible {{ display: block; }}

  /* Main layout */
  .shell {{
    max-width: 1480px;
    margin: 0 auto;
    padding: 18px 24px 40px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }}

  /* Unified KPI strip */
  .kpi-strip {{
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
  }}

  .kpi-cell {{
    padding: 14px 16px;
    border-right: 1px solid var(--border);
    min-width: 0;
  }}

  .kpi-cell:last-child {{ border-right: none; }}

  .kpi-label {{
    font-size: 12px;
    font-weight: 600;
    color: var(--text-muted);
    letter-spacing: 0.03em;
    text-transform: uppercase;
  }}

  .kpi-val {{
    margin-top: 6px;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--text);
    font-variant-numeric: tabular-nums;
  }}

  .kpi-val.is-ok {{ color: #6be2ae; }}
  .kpi-val.is-err {{ color: #f68d94; }}
  .kpi-val.is-warn {{ color: #f0c265; }}

  .kpi-sub {{
    margin-top: 4px;
    font-size: 12.5px;
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
    overflow-wrap: anywhere;
  }}

  /* Filter & Case Selector */
  .toolbar {{
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}

  .filter-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }}

  .pill {{
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-height: 44px;
    padding: 0 13px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-secondary);
    font-size: 13.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
  }}

  .pill:hover {{ background: var(--surface-raised); color: var(--text); border-color: var(--border-strong); }}
  .pill.active {{ background: var(--accent-soft); border-color: var(--accent); color: var(--text); }}
  .pill.pill-lie.active {{ background: var(--err-soft); border-color: var(--err); color: #ffd1d4; }}

  .pill-count {{
    font-family: var(--font-mono);
    font-size: 12px;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }}

  .pill.active .pill-count {{ color: var(--text-secondary); }}

  .case-strip {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    padding-bottom: 2px;
    scrollbar-width: thin;
    scrollbar-color: var(--border-strong) transparent;
  }}

  .case-chip {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 13px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-secondary);
    font-family: var(--font-mono);
    font-size: 13px;
    cursor: pointer;
    white-space: nowrap;
    flex-shrink: 0;
  }}

  .case-chip:hover {{ background: var(--surface-raised); color: var(--text); }}
  .case-chip.active {{ background: var(--surface-raised); border-color: var(--accent); color: var(--text); }}

  .dot {{
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }}
  .dot-ok {{ background: var(--ok); }}
  .dot-lie {{ background: var(--err); }}
  .dot-miss {{ background: var(--warn); }}
  .dot-none {{ background: var(--text-muted); }}

  /* Main Side-by-Side Explorer */
  .explorer {{
    display: grid;
    grid-template-columns: minmax(320px, 0.86fr) minmax(0, 1.34fr);
    gap: 16px;
    align-items: start;
  }}

  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
    min-width: 0;
  }}

  .panel-head {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 13px 16px;
    background: var(--surface-raised);
    border-bottom: 1px solid var(--border);
  }}

  .panel-title {{
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.01em;
    color: var(--text);
  }}

  .panel-title code {{
    font-family: var(--font-mono);
    font-size: 13.5px;
    color: #cabdff;
    font-weight: 600;
  }}

  .seg-group {{
    display: inline-flex;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    overflow: hidden;
    background: var(--surface-sunken);
  }}

  .seg-btn {{
    min-height: 44px;
    padding: 0 12px;
    border: none;
    border-right: 1px solid var(--border);
    background: transparent;
    color: var(--text-secondary);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }}

  .seg-btn:last-child {{ border-right: none; }}
  .seg-btn:hover {{ background: var(--surface-raised); color: var(--text); }}
  .seg-btn.active {{ background: var(--accent-soft); color: var(--text); }}
  .seg-btn:disabled {{ opacity: 0.45; cursor: not-allowed; }}

  .badge-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    padding: 11px 16px;
    border-bottom: 1px solid var(--border);
  }}

  .badge {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    border: 1px solid var(--border-strong);
    background: var(--surface-raised);
    color: var(--text-secondary);
    font-size: 12px;
    font-weight: 600;
    font-family: var(--font-mono);
    white-space: nowrap;
  }}

  .badge-ok {{ background: var(--ok-soft); border-color: rgba(52, 199, 138, 0.45); color: #6be2ae; }}
  .badge-err {{ background: var(--err-soft); border-color: rgba(229, 91, 101, 0.55); color: #ff9fa5; }}
  .badge-warn {{ background: var(--warn-soft); border-color: rgba(224, 166, 59, 0.48); color: #f4ca76; }}
  .badge-info {{ background: var(--accent-soft); border-color: rgba(124, 93, 250, 0.45); color: #cdc1ff; }}

  .crop-selector {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 9px 16px;
    border-bottom: 1px solid var(--border);
    background: var(--surface-sunken);
  }}

  .crop-chip {{
    min-height: 44px;
    padding: 0 11px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-secondary);
    font-family: var(--font-mono);
    font-size: 12px;
    cursor: pointer;
  }}

  .crop-chip.active {{ border-color: var(--accent); background: var(--accent-soft); color: var(--text); }}

  .scan-well {{
    padding: 16px;
    background: var(--surface-sunken);
    display: flex;
    justify-content: center;
    align-items: center;
    min-height: 320px;
  }}

  .scan-well img {{
    display: block;
    max-width: 100%;
    max-height: 620px;
    width: auto;
    height: auto;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: #ffffff;
  }}

  .scan-fallback {{
    width: 100%;
    padding: 20px;
    border-radius: 8px;
    border: 1px dashed var(--border-strong);
    background: var(--surface);
    color: var(--text-secondary);
    font-size: 14px;
  }}

  .scan-fallback h3 {{
    margin: 0 0 8px;
    font-size: 15px;
    color: var(--text);
  }}

  .scan-fallback p {{
    margin: 0 0 12px;
    color: var(--text-muted);
    font-size: 13.5px;
  }}

  .meta-kv {{
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 5px 14px;
    font-size: 13px;
  }}

  .meta-kv dt {{ color: var(--text-muted); }}
  .meta-kv dd {{
    margin: 0;
    color: var(--text);
    font-family: var(--font-mono);
    overflow-wrap: anywhere;
  }}

  .oracle-strip {{
    padding: 12px 16px;
    border-top: 1px solid var(--border);
    background: var(--surface);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}

  .oracle-head {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.03em;
  }}

  .oracle-rows {{
    display: flex;
    flex-direction: column;
    gap: 6px;
  }}

  .oracle-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    background: var(--surface-sunken);
    border: 1px solid var(--border);
    font-size: 13px;
  }}

  /* Right panel: release comparison waterfall */
  .releases-wrap {{
    display: flex;
    flex-direction: column;
  }}

  .release-block {{
    border-bottom: 1px solid var(--border);
  }}

  .release-block:last-child {{ border-bottom: none; }}

  .release-head {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 12px;
    padding: 12px 16px;
    background: var(--surface-raised);
    border-bottom: 1px solid var(--border);
  }}

  .release-name {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    font-family: var(--font-mono);
    font-size: 13.5px;
    font-weight: 700;
    color: var(--text);
  }}

  .release-metrics {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px 14px;
    padding: 9px 16px;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }}

  .release-metrics b {{ color: var(--text); }}

  .axis-row {{
    display: grid;
    grid-template-columns: minmax(220px, 300px) minmax(110px, 1fr) 82px;
    gap: 10px;
    padding: 7px 16px 4px;
    font-family: var(--font-mono);
    font-size: 11.5px;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }}

  .axis-ticks {{
    display: flex;
    justify-content: space-between;
  }}

  .span-list {{
    padding: 4px 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}

  .span-item {{
    border-radius: var(--radius-sm);
    border: 1px solid transparent;
  }}

  .span-item.open {{
    border-color: var(--border-strong);
    background: var(--surface-sunken);
  }}

  .span-btn {{
    width: 100%;
    min-height: 44px;
    display: grid;
    grid-template-columns: minmax(220px, 300px) minmax(110px, 1fr) 82px;
    gap: 10px;
    align-items: center;
    padding: 6px 8px;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text);
    text-align: left;
    cursor: pointer;
    font-size: 13px;
    transition: background-color 120ms ease;
  }}

  .span-btn:hover {{ background: var(--surface-hover); }}

  .span-info {{
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-width: 0;
  }}

  .span-info.child {{
    padding-left: 14px;
  }}

  .span-top {{
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }}

  .op-dot {{
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex-shrink: 0;
  }}
  .op-agent {{ background: var(--span-agent); }}
  .op-chat {{ background: var(--span-chat); }}
  .op-tool {{ background: var(--span-tool); }}
  .op-verify {{ background: var(--span-verify); }}
  .op-err {{ background: var(--err); }}

  .span-name {{
    font-family: var(--font-mono);
    font-size: 12.5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--text);
  }}

  .span-tags {{
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    align-items: center;
  }}

  .op-tag {{
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--text-muted);
  }}

  .outcome-pill {{
    font-family: var(--font-mono);
    font-size: 11px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    border: 1px solid var(--border-strong);
  }}
  .outcome-ok {{ color: #6be2ae; background: var(--ok-soft); border-color: rgba(52, 199, 138, 0.4); }}
  .outcome-schema_error, .outcome-error {{ color: #ff9fa5; background: var(--err-soft); border-color: rgba(229, 91, 101, 0.5); }}
  .outcome-math_mismatch, .outcome-escalated {{ color: #f4ca76; background: var(--warn-soft); border-color: rgba(224, 166, 59, 0.45); }}

  .bar-track {{
    position: relative;
    height: 18px;
    border-radius: 4px;
    background: #0b0912;
    border: 1px solid var(--border);
    overflow: hidden;
  }}

  .bar {{
    position: absolute;
    top: 2px;
    bottom: 2px;
    border-radius: 3px;
    min-width: 4px;
  }}
  .bar-agent {{ background: var(--span-agent); }}
  .bar-chat {{ background: var(--span-chat); }}
  .bar-tool {{ background: var(--span-tool); }}
  .bar-verify {{ background: var(--span-verify); }}
  .bar-err {{ background: var(--err); }}
  .bar-warn {{ background: var(--warn); }}

  .dur {{
    text-align: right;
    font-family: var(--font-mono);
    font-size: 12.5px;
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}

  .span-drawer {{
    padding: 12px 14px 14px;
    border-top: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}

  .drawer-actions {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }}

  .attr-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    gap: 8px;
  }}

  .attr-box {{
    padding: 8px 10px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--surface);
    min-width: 0;
  }}

  .attr-k {{
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--text-muted);
    overflow-wrap: anywhere;
  }}

  .attr-v {{
    margin-top: 3px;
    font-family: var(--font-mono);
    font-size: 12.5px;
    color: var(--text);
    overflow-wrap: anywhere;
  }}

  pre.json-view {{
    margin: 0;
    padding: 12px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: #09070f;
    color: #ddd6f2;
    font-family: var(--font-mono);
    font-size: 12.5px;
    line-height: 1.45;
    overflow-x: auto;
    max-height: 320px;
  }}

  .empty-box {{
    padding: 36px 24px;
    text-align: center;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    color: var(--text-secondary);
  }}

  .empty-box h2 {{
    margin: 0 0 8px;
    font-size: 17px;
    color: var(--text);
  }}

  .empty-box p {{
    margin: 0 auto 16px;
    max-width: 560px;
    color: var(--text-muted);
  }}

  .legend {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px 16px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--border);
    font-size: 12.5px;
    color: var(--text-muted);
  }}

  .legend-item {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-family: var(--font-mono);
  }}

  footer {{
    max-width: 1480px;
    margin: 0 auto;
    padding: 18px 24px 32px;
    border-top: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 8px 16px;
    color: var(--text-muted);
    font-size: 13px;
  }}

  /* Responsive */
  @media (max-width: 1180px) {{
    .kpi-strip {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
    .kpi-cell:nth-child(3) {{ border-right: none; }}
    .kpi-cell:nth-child(1),
    .kpi-cell:nth-child(2),
    .kpi-cell:nth-child(3) {{ border-bottom: 1px solid var(--border); }}
  }}

  @media (max-width: 900px) {{
    .topbar {{ padding: 14px 16px; }}
    .banner {{ padding: 10px 16px; }}
    .shell {{ padding: 14px 16px 32px; }}
    .explorer {{ grid-template-columns: 1fr; }}
    .case-strip {{ flex-wrap: nowrap; overflow-x: auto; padding-bottom: 4px; }}
    .kpi-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .kpi-cell {{ padding: 12px 13px; border-right: 1px solid var(--border); border-bottom: 1px solid var(--border); }}
    .kpi-cell:nth-child(2n) {{ border-right: none; }}
    .kpi-cell:nth-last-child(-n+2) {{ border-bottom: none; }}
    .kpi-val {{ font-size: 20px; }}
    .axis-row {{ display: none; }}
    .span-btn {{
      grid-template-columns: 1fr auto;
      gap: 6px 10px;
    }}
    .bar-track {{ grid-column: 1 / -1; height: 14px; }}
    .dur {{ grid-row: 1; grid-column: 2; }}
    footer {{ padding: 16px; }}
  }}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <div class="brand-mark" aria-hidden="true">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M12 3l8 3v6c0 5-3.4 8.2-8 9-4.6-.8-8-4-8-9V6l8-3z"></path>
        <path d="M7.5 12h2.2l1.6-3 2.1 6 1.6-3h1.5"></path>
      </svg>
    </div>
    <div>
      <h1>{title_text}</h1>
      <p class="brand-sub">Multimodal scan preview &amp; release comparison waterfall by Angelo (DAJabonite)</p>
    </div>
  </div>
  <div class="loader-bar">
    <label class="btn">Load v1 JSON<input type="file" id="fileV1" accept=".json,application/json"></label>
    <label class="btn">Load v2 JSON<input type="file" id="fileV2" accept=".json,application/json"></label>
    <label class="btn">Load L4 JSON<input type="file" id="fileL4" accept=".json,application/json"></label>
    <button type="button" class="btn btn-ghost" id="clearL4" hidden>Clear L4</button>
  </div>
</header>

<div id="modeBanner" class="banner {safe_banner_cls}" role="status">
  <span class="banner-dot" aria-hidden="true"></span>
  <span id="modeBannerText">{safe_banner}</span>
</div>
<div id="errorNotice" class="notice" role="alert"></div>

<main class="shell">
  <section id="kpiStrip" class="kpi-strip" aria-label="Filtered trace KPIs"></section>

  <section class="toolbar" aria-label="Filters and scan selector">
    <div id="filterRow" class="filter-row"></div>
    <div id="caseStrip" class="case-strip"></div>
  </section>

  <div id="contentRoot"></div>
</main>

<footer>
  <span>Built by Angelo (DAJabonite) &bull; Synthetic zero-PII invoice fixtures</span>
  <span>Sentry SDK 3.x Agent Tracing Challenge (#sentrychallenge)</span>
</footer>

<script>
const INITIAL_STATE = {embedded};
const FAILURE_CLASSES = {json.dumps(list(FAILURE_CLASSES))};
const SAFE_ID_RE = /^[A-Za-z0-9._-]+$/;

const LEGACY_CLASS_MAP = {{
  case_01_clean_baseline: "clean_baseline",
  case_02_eu_decimal_trap: "eu_decimal_locale",
  case_03_accounting_parens_credit: "accounting_parens_credit",
  case_06_missing_cell_escalation: "corrupted_missing_cell"
}};

let appState = {{
  v1: INITIAL_STATE.v1 || null,
  v2: INITIAL_STATE.v2 || null,
  l4: INITIAL_STATE.l4 || null,
  scansRel: INITIAL_STATE.scansRel || "../scans",
  scanManifest: INITIAL_STATE.scanManifest || {{}},
  availableCrops: new Set(INITIAL_STATE.availableCrops || []),
  activeFilter: "all",
  selectedId: null,
  imageMode: "original",
  selectedCropId: null,
  expandedSpanKey: null
}};

function esc(value) {{
  return String(value ?? "").replace(/[&<>"']/g, ch => ({{
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  }}[ch]));
}}

function safeJsonParse(raw) {{
  if (raw && typeof raw === "object") return raw;
  if (typeof raw !== "string") return null;
  try {{
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  }} catch (_err) {{
    return null;
  }}
}}

function formatDuration(ms) {{
  const n = Number(ms);
  if (!Number.isFinite(n)) return "0.0 ms";
  if (n >= 1000) return (n / 1000).toFixed(2) + " s";
  return n.toFixed(1) + " ms";
}}

function formatDelta(before, after, unit) {{
  if (!Number.isFinite(before) || !Number.isFinite(after)) return "";
  if (before === 0) return after === 0 ? "0%" : "+" + after + (unit || "");
  const pct = ((after - before) / before) * 100;
  return (pct >= 0 ? "+" : "") + pct.toFixed(1) + "%";
}}

function showError(msg) {{
  const el = document.getElementById("errorNotice");
  if (!msg) {{
    el.textContent = "";
    el.classList.remove("visible");
    return;
  }}
  el.textContent = msg;
  el.classList.add("visible");
}}

function releaseLabel(trackKey, traceObj) {{
  if (!traceObj) return trackKey;
  if (typeof traceObj.release === "string" && traceObj.release.trim()) return traceObj.release.trim();
  const cases = Array.isArray(traceObj.cases) ? traceObj.cases : [];
  for (const c of cases) {{
    for (const sp of (c.spans || [])) {{
      const rel = sp.attributes && sp.attributes["invoiceguard.release"];
      if (typeof rel === "string" && rel.trim()) return rel.trim();
    }}
  }}
  const hasScan = cases.some(c => typeof c.scan_id === "string" && c.scan_id);
  if (trackKey === "l4") return "invoiceguard@2.0.0-openweight-l4";
  if (trackKey === "v1") return hasScan ? "invoiceguard@1.0.0-vision" : "v1 (legacy baseline)";
  return hasScan ? "invoiceguard@2.0.0-hybrid" : "v2 (legacy fixed)";
}}

function getCaseKey(caseObj) {{
  if (!caseObj) return "";
  if (typeof caseObj.scan_id === "string" && caseObj.scan_id.trim()) return caseObj.scan_id.trim();
  if (typeof caseObj.case_id === "string" && caseObj.case_id.trim()) return caseObj.case_id.trim();
  return "";
}}

function findVerifySpan(caseObj) {{
  if (!caseObj || !Array.isArray(caseObj.spans)) return null;
  return caseObj.spans.find(sp => sp.op === "invoiceguard.verify") || null;
}}

function extractSpanOutcome(span) {{
  if (!span) return null;
  const attrs = span.attributes || {{}};
  if (typeof attrs["tool.outcome"] === "string" && attrs["tool.outcome"]) {{
    return attrs["tool.outcome"];
  }}
  if (attrs["error.type"] === "SchemaValidationError") return "schema_error";
  if (span.op === "gen_ai.execute_tool") {{
    const outObj = safeJsonParse(attrs["gen_ai.tool.output"]);
    if (outObj && typeof outObj.tool_outcome === "string" && outObj.tool_outcome) {{
      return outObj.tool_outcome;
    }}
    if (span.status === "error" || span.status === "internal_error") return "error";
    return "ok";
  }}
  if (span.op === "invoiceguard.verify") {{
    if (attrs["invoice.silent_lie"] === true) return "error";
    if (attrs["invoice.verifier_agree"] === true) return "ok";
  }}
  return null;
}}

function isSchemaErrorSpan(span) {{
  if (!span) return false;
  const attrs = span.attributes || {{}};
  return attrs["tool.outcome"] === "schema_error" || attrs["error.type"] === "SchemaValidationError";
}}

function extractCaseMeta(caseObj) {{
  if (!caseObj) return null;
  const verify = findVerifySpan(caseObj);
  const vAttrs = (verify && verify.attributes) || {{}};
  const key = getCaseKey(caseObj);
  const manifest = appState.scanManifest[key] || {{}};

  let failureClass = caseObj.failure_class || vAttrs["invoice.failure_class"] || null;
  if (!failureClass && LEGACY_CLASS_MAP[key]) failureClass = LEGACY_CLASS_MAP[key];

  const skewRaw = caseObj.skew_deg !== undefined ? caseObj.skew_deg : vAttrs["invoice.skew_deg"];
  const skewDeg = (typeof skewRaw === "number" && Number.isFinite(skewRaw)) ? skewRaw : null;

  const dpiRaw = caseObj.dpi !== undefined ? caseObj.dpi : (vAttrs["invoice.dpi"] !== undefined ? vAttrs["invoice.dpi"] : manifest.dpi);
  const dpi = (typeof dpiRaw === "number" && Number.isFinite(dpiRaw)) ? dpiRaw : null;

  let silentLie = false;
  let silentLieSource = "none";
  if (typeof caseObj.silent_lie === "boolean") {{
    silentLie = caseObj.silent_lie;
    silentLieSource = "oracle";
  }} else if (typeof vAttrs["invoice.silent_lie"] === "boolean") {{
    silentLie = vAttrs["invoice.silent_lie"];
    silentLieSource = "oracle";
  }} else if (caseObj.verdict === "CLEAN" && caseObj.expected_verdict && caseObj.expected_verdict !== "CLEAN") {{
    silentLie = true;
    silentLieSource = "inferred";
  }}

  let verifierAgree = null;
  if (typeof caseObj.verifier_agree === "boolean") {{
    verifierAgree = caseObj.verifier_agree;
  }} else if (typeof vAttrs["invoice.verifier_agree"] === "boolean") {{
    verifierAgree = vAttrs["invoice.verifier_agree"];
  }} else if (typeof caseObj.accurate === "boolean") {{
    verifierAgree = caseObj.accurate;
  }}

  const expectedVerdict = caseObj.expected_verdict || vAttrs["invoice.expected_verdict"] || null;
  const expectedTotal = caseObj.expected_total !== undefined ? caseObj.expected_total : (vAttrs["invoice.expected_total"] ?? null);
  const oracleVerified = typeof vAttrs["invoice.oracle_sha256_verified"] === "boolean"
    ? vAttrs["invoice.oracle_sha256_verified"]
    : (typeof caseObj.oracle_sha256_verified === "boolean" ? caseObj.oracle_sha256_verified : null);
  const agentClaimedClean = typeof vAttrs["invoice.agent_claimed_clean"] === "boolean"
    ? vAttrs["invoice.agent_claimed_clean"]
    : (caseObj.verdict === "CLEAN");

  return {{
    key,
    failureClass,
    skewDeg,
    dpi,
    silentLie,
    silentLieSource,
    verifierAgree,
    expectedVerdict,
    expectedTotal,
    oracleVerified,
    agentClaimedClean
  }};
}}

function extractCropsFromCase(caseObj) {{
  const crops = [];
  if (!caseObj || !Array.isArray(caseObj.spans)) return crops;
  const seen = new Set();
  for (const sp of caseObj.spans) {{
    const attrs = sp.attributes || {{}};
    const outObj = safeJsonParse(attrs["gen_ai.tool.output"]);
    const inObj = safeJsonParse(attrs["gen_ai.tool.input"]);
    let cropId = attrs["invoice.crop_id"] || (outObj && outObj.crop_id) || null;
    if (typeof cropId !== "string") continue;
    cropId = cropId.replace(/\\.png$/i, "");
    if (!SAFE_ID_RE.test(cropId) || seen.has(cropId)) continue;
    seen.add(cropId);
    const region = (inObj && inObj.region) || (outObj && outObj.region) || "crop";
    crops.push({{
      cropId,
      region,
      width: outObj && outObj.width,
      height: outObj && outObj.height,
      path: `${{appState.scansRel}}/crops/${{encodeURIComponent(cropId)}}.png`
    }});
  }}
  return crops;
}}

function activeTracks() {{
  const list = [];
  if (appState.v1) list.push({{ key: "v1", data: appState.v1, label: releaseLabel("v1", appState.v1) }});
  if (appState.v2) list.push({{ key: "v2", data: appState.v2, label: releaseLabel("v2", appState.v2) }});
  if (appState.l4) list.push({{ key: "l4", data: appState.l4, label: releaseLabel("l4", appState.l4) }});
  return list;
}}

function buildCaseIndex() {{
  const tracks = activeTracks();
  const byId = new Map();
  const orderedIds = [];

  for (const t of tracks) {{
    for (const c of (t.data.cases || [])) {{
      const id = getCaseKey(c);
      if (!id) continue;
      if (!byId.has(id)) {{
        byId.set(id, {{ id, tracks: {{}}, metas: {{}}, failureClass: null, anySilentLie: false, v1SilentLie: false, v2SilentLie: false, l4SilentLie: false }});
        orderedIds.push(id);
      }}
      const rec = byId.get(id);
      rec.tracks[t.key] = c;
      const meta = extractCaseMeta(c);
      rec.metas[t.key] = meta;
      if (!rec.failureClass && meta.failureClass) rec.failureClass = meta.failureClass;
      if (meta.silentLie) {{
        rec.anySilentLie = true;
        if (t.key === "v1") rec.v1SilentLie = true;
        if (t.key === "v2") rec.v2SilentLie = true;
        if (t.key === "l4") rec.l4SilentLie = true;
      }}
    }}
  }}
  return orderedIds.map(id => byId.get(id));
}}

function filterRecords(records, filterName) {{
  if (filterName === "all") return records;
  if (filterName === "silent_lies") return records.filter(r => r.anySilentLie);
  return records.filter(r => r.failureClass === filterName);
}}

function aggregateTrack(records, trackKey) {{
  let cases = 0;
  let agree = 0;
  let silentLies = 0;
  let tokens = 0;
  let toolCalls = 0;
  let dupes = 0;
  let durationMs = 0;
  let schemaErrors = 0;
  let schemaRecoveries = 0;
  for (const r of records) {{
    const c = r.tracks[trackKey];
    const m = r.metas[trackKey];
    if (!c) continue;
    cases += 1;
    if (m.verifierAgree) agree += 1;
    if (m.silentLie) silentLies += 1;
    tokens += Number(c.total_tokens || 0);
    toolCalls += Number(c.tool_calls || 0);
    dupes += Number(c.duplicate_tool_calls || 0);
    durationMs += Number(c.duration_ms || 0);
    let caseSchemaErrs = 0;
    for (const sp of (c.spans || [])) {{
      if (isSchemaErrorSpan(sp)) caseSchemaErrs += 1;
    }}
    schemaErrors += caseSchemaErrs;
    if (caseSchemaErrs > 0 && m.verifierAgree) schemaRecoveries += caseSchemaErrs;
  }}
  return {{
    cases,
    agree,
    accuracyPct: cases ? (agree / cases) * 100 : 0,
    silentLies,
    tokens,
    toolCalls,
    dupes,
    durationMs,
    avgMs: cases ? durationMs / cases : 0,
    schemaErrors,
    schemaRecoveries
  }};
}}

function renderBanner() {{
  const tracks = activeTracks();
  const banner = document.getElementById("modeBanner");
  const text = document.getElementById("modeBannerText");
  document.getElementById("clearL4").hidden = !appState.l4;
  if (!tracks.length) {{
    banner.className = "banner banner-empty";
    text.textContent = "EMPTY TRACE STATE — No trace JSON files loaded. Use Load v1 JSON / Load v2 JSON / Load L4 JSON above.";
    return;
  }}
  const modes = tracks.map(t => String(t.data.mode || "dry-run"));
  if (modes.every(m => m === "live")) {{
    banner.className = "banner banner-live";
    text.textContent = "LIVE TRACE DATA — Recorded from real model usage and Sentry SDK 3.x instrumentation (" + tracks.map(t => t.label).join(" vs ") + ").";
  }} else if (modes.some(m => m === "live")) {{
    banner.className = "banner banner-dry";
    text.textContent = "DRY-RUN SAMPLE — Mixed modes loaded (" + tracks.map(t => t.label + ": " + (t.data.mode || "dry-run")).join(", ") + "). Non-live spans use simulated estimates.";
  }} else {{
    banner.className = "banner banner-dry";
    text.textContent = "DRY-RUN SAMPLE — Offline simulated tokens and timings (NOT live model or Sentry metrics). Load live JSON files to inspect real runs.";
  }}
}}

function renderKPIs(filteredRecords) {{
  const el = document.getElementById("kpiStrip");
  const tracks = activeTracks();
  if (!tracks.length) {{
    el.innerHTML = [
      ["Accuracy", "—", "Load trace JSON"],
      ["Silent Lies Caught", "—", "Requires trace data"],
      ["Total Tokens", "—", "—"],
      ["Schema Errors / Recoveries", "—", "—"],
      ["Tool Calls", "—", "—"],
      ["Latency", "—", "—"]
    ].map(([l, v, s]) => `<div class="kpi-cell"><div class="kpi-label">${{esc(l)}}</div><div class="kpi-val">${{esc(v)}}</div><div class="kpi-sub">${{esc(s)}}</div></div>`).join("");
    return;
  }}

  const s1 = appState.v1 ? aggregateTrack(filteredRecords, "v1") : null;
  const s2 = appState.v2 ? aggregateTrack(filteredRecords, "v2") : null;
  const sL = appState.l4 ? aggregateTrack(filteredRecords, "l4") : null;
  const primary = (s2 && s2.cases > 0) ? s2 : ((s1 && s1.cases > 0) ? s1 : sL);
  const hasBoth = Boolean(s1 && s2 && s1.cases > 0 && s2.cases > 0);
  const l4Note = (sL && sL.cases > 0) ? ` • L4: ` : "";

  const caughtDelta = hasBoth ? Math.max(0, s1.silentLies - s2.silentLies) : 0;
  const silentMain = hasBoth
    ? (s2.silentLies === 0 ? `${{caughtDelta}} fixed` : `${{s2.silentLies}} left`)
    : `${{primary ? primary.silentLies : 0}} lies`;
  const silentCls = hasBoth
    ? (s2.silentLies === 0 ? "is-ok" : "is-err")
    : (primary && primary.silentLies > 0 ? "is-err" : "is-ok");
  const silentSub = hasBoth
    ? `v1: ${{s1.silentLies}} → v2: ${{s2.silentLies}}${{l4Note ? l4Note + sL.silentLies : ""}}`
    : (sL && sL.cases > 0 ? `L4: ${{sL.silentLies}}` : `${{primary ? primary.cases : 0}} case(s) shown`);

  const accMain = primary ? `${{primary.accuracyPct.toFixed(1)}}%` : "—";
  const accCls = primary && primary.accuracyPct >= 99.9 ? "is-ok" : (primary && primary.accuracyPct < 60 ? "is-err" : "is-warn");
  const accSub = hasBoth
    ? `v1: ${{s1.agree}}/${{s1.cases}} (${{s1.accuracyPct.toFixed(1)}}%) → v2: ${{s2.agree}}/${{s2.cases}}${{l4Note ? l4Note + sL.agree + "/" + sL.cases : ""}}`
    : (primary ? `${{primary.agree}}/${{primary.cases}} agree` : "—");

  const tokMain = primary ? primary.tokens.toLocaleString() : "—";
  const tokSub = hasBoth
    ? `v1: ${{s1.tokens.toLocaleString()}} (${{formatDelta(s1.tokens, s2.tokens)}})${{l4Note ? l4Note + sL.tokens.toLocaleString() : ""}}`
    : (sL && sL.cases > 0 ? `L4: ${{sL.tokens.toLocaleString()}}` : "filtered sum");

  const schErr = primary ? primary.schemaErrors : 0;
  const schRec = primary ? primary.schemaRecoveries : 0;
  const schMain = `${{schErr}} / ${{schRec}}`;
  const schSub = hasBoth
    ? `v1: ${{s1.schemaErrors}} err • v2: ${{s2.schemaRecoveries}} recovered${{l4Note ? l4Note + sL.schemaErrors + "/" + sL.schemaRecoveries : ""}}`
    : "errors / recovered";

  const toolMain = primary ? String(primary.toolCalls) : "—";
  const toolSub = hasBoth
    ? `v1: ${{s1.toolCalls}} (${{formatDelta(s1.toolCalls, s2.toolCalls)}}) • dupes: ${{s2.dupes}}`
    : (primary ? `dupes: ${{primary.dupes}}` : "—");

  const latMain = primary ? formatDuration(primary.durationMs) : "—";
  const latSub = hasBoth
    ? `v1: ${{formatDuration(s1.durationMs)}} (${{formatDelta(s1.durationMs, s2.durationMs)}}) • avg ${{formatDuration(s2.avgMs)}}`
    : (primary ? `avg ${{formatDuration(primary.avgMs)}}` : "—");

  const cells = [
    ["Accuracy", accMain, accSub, accCls],
    ["Silent Lies Caught", silentMain, silentSub, silentCls],
    ["Total Tokens", tokMain, tokSub, ""],
    ["Schema Errors / Recoveries", schMain, schSub, schErr > schRec ? "is-warn" : ""],
    ["Tool Calls", toolMain, toolSub, ""],
    ["Latency", latMain, latSub, ""]
  ];

  el.innerHTML = cells.map(([l, v, s, cls]) =>
    `<div class="kpi-cell"><div class="kpi-label">${{esc(l)}}</div><div class="kpi-val ${{cls}}">${{esc(v)}}</div><div class="kpi-sub">${{esc(s)}}</div></div>`
  ).join("");
}}

function renderFiltersAndCases(allRecords, filteredRecords) {{
  const filterRow = document.getElementById("filterRow");
  const caseStrip = document.getElementById("caseStrip");

  const counts = {{
    all: allRecords.length,
    silent_lies: allRecords.filter(r => r.anySilentLie).length
  }};
  for (const fc of FAILURE_CLASSES) {{
    counts[fc] = allRecords.filter(r => r.failureClass === fc).length;
  }}

  const pills = [
    {{ id: "all", label: "All", cls: "" }},
    {{ id: "silent_lies", label: "Silent Lies Only", cls: "pill-lie" }},
    ...FAILURE_CLASSES.map(fc => ({{ id: fc, label: fc, cls: "" }}))
  ];

  filterRow.innerHTML = pills.map(p => {{
    const active = appState.activeFilter === p.id ? "active" : "";
    return `<button type="button" class="pill ${{p.cls}} ${{active}}" data-filter="${{esc(p.id)}}">${{esc(p.label)}} <span class="pill-count">${{counts[p.id]}}</span></button>`;
  }}).join("");

  filterRow.querySelectorAll("button[data-filter]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.activeFilter = btn.dataset.filter;
      appState.expandedSpanKey = null;
      appState.selectedCropId = null;
      renderApp();
    }});
  }});

  if (!filteredRecords.length) {{
    caseStrip.innerHTML = "";
    return;
  }}

  caseStrip.innerHTML = filteredRecords.map(r => {{
    const primaryMeta = r.metas.v2 || r.metas.v1 || r.metas.l4;
    let dotCls = "dot-ok";
    if (r.v2SilentLie || (!r.tracks.v2 && r.anySilentLie)) dotCls = "dot-lie";
    else if (r.v1SilentLie) dotCls = "dot-miss";
    else if (primaryMeta && primaryMeta.verifierAgree === false) dotCls = "dot-miss";
    const active = r.id === appState.selectedId ? "active" : "";
    return `<button type="button" class="case-chip ${{active}}" data-case-id="${{esc(r.id)}}"><span class="dot ${{dotCls}}" aria-hidden="true"></span>${{esc(r.id)}}</button>`;
  }}).join("");

  caseStrip.querySelectorAll("button[data-case-id]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedId = btn.dataset.caseId;
      appState.expandedSpanKey = null;
      appState.selectedCropId = null;
      appState.imageMode = "original";
      renderApp();
    }});
  }});
}}

function extractFallbackSummary(record) {{
  const manifest = appState.scanManifest[record.id] || {{}};
  const c = record.tracks.v2 || record.tracks.v1 || record.tracks.l4;
  let vendor = manifest.vendor || null;
  let invoiceNo = manifest.invoice_no || null;
  let currency = null;
  let rowCount = null;
  if (c && Array.isArray(c.spans)) {{
    for (const sp of c.spans) {{
      const out = safeJsonParse(sp.attributes && sp.attributes["gen_ai.tool.output"]);
      if (!out) continue;
      if (!invoiceNo && out.invoice_number) invoiceNo = out.invoice_number;
      if (!currency && out.currency) currency = out.currency;
      if (rowCount === null && typeof out.row_count === "number") rowCount = out.row_count;
      if (rowCount === null && typeof out.rows_checked === "number") rowCount = out.rows_checked;
    }}
  }}
  return {{
    vendor,
    invoiceNo,
    currency,
    rowCount,
    width: manifest.width,
    height: manifest.height,
    dpi: manifest.dpi,
    expectedVerdict: (record.metas.v2 || record.metas.v1 || record.metas.l4 || {{}}).expectedVerdict
  }};
}}

function buildFallbackHtml(record, reason) {{
  const info = extractFallbackSummary(record);
  const rows = [];
  if (info.invoiceNo) rows.push(["Invoice No", info.invoiceNo]);
  if (info.vendor) rows.push(["Vendor", info.vendor]);
  if (info.currency) rows.push(["Currency", info.currency]);
  if (info.rowCount !== null) rows.push(["Rows", String(info.rowCount)]);
  if (info.width && info.height) rows.push(["Dimensions", `${{info.width}}×${{info.height}} px`]);
  if (info.dpi) rows.push(["DPI", String(info.dpi)]);
  if (info.expectedVerdict) rows.push(["Expected Verdict", info.expectedVerdict]);
  const dl = rows.length
    ? `<dl class="meta-kv">${{rows.map(([k, v]) => `<dt>${{esc(k)}}</dt><dd>${{esc(v)}}</dd>`).join("")}}</dl>`
    : "";
  return `<div class="scan-fallback">
    <h3>Image preview unavailable</h3>
    <p>${{esc(reason)}}</p>
    ${{dl}}
  </div>`;
}}

function collectAllCrops(record) {{
  const out = [];
  const seen = new Set();
  for (const key of ["v2", "l4", "v1"]) {{
    for (const crop of extractCropsFromCase(record.tracks[key])) {{
      if (seen.has(crop.cropId)) continue;
      seen.add(crop.cropId);
      out.push({{ ...crop, trackKey: key, existsLocally: appState.availableCrops.has(crop.cropId) }});
    }}
  }}
  return out;
}}

function renderScanPanel(record) {{
  const crops = collectAllCrops(record);
  const hasCrops = crops.length > 0;
  if (!hasCrops && appState.imageMode === "crop") {{
    appState.imageMode = "original";
  }}
  if (hasCrops && (!appState.selectedCropId || !crops.some(cr => cr.cropId === appState.selectedCropId))) {{
    appState.selectedCropId = crops[0].cropId;
  }}
  const activeCrop = hasCrops ? crops.find(cr => cr.cropId === appState.selectedCropId) || crops[0] : null;
  const primaryMeta = record.metas.v2 || record.metas.v1 || record.metas.l4;
  const isScanLike = /^scan_[0-9]+$/i.test(record.id) || Boolean(appState.scanManifest[record.id]);
  const origSrc = SAFE_ID_RE.test(record.id)
    ? `${{appState.scansRel}}/${{encodeURIComponent(record.id)}}.png`
    : "";

  const badges = [];
  if (record.failureClass) badges.push(`<span class="badge badge-info">${{esc(record.failureClass)}}</span>`);
  if (primaryMeta && primaryMeta.skewDeg !== null) badges.push(`<span class="badge">${{esc(primaryMeta.skewDeg.toFixed(1))}}° skew</span>`);
  if (primaryMeta && primaryMeta.dpi !== null) badges.push(`<span class="badge">${{esc(primaryMeta.dpi)}} DPI</span>`);

  for (const t of activeTracks()) {{
    const m = record.metas[t.key];
    if (!m) continue;
    if (m.silentLie) {{
      const note = m.silentLieSource === "inferred" ? " (inferred)" : "";
      badges.push(`<span class="badge badge-err">${{esc(t.key)}}: silent_lie=true${{esc(note)}}</span>`);
    }} else if (m.verifierAgree) {{
      badges.push(`<span class="badge badge-ok">${{esc(t.key)}}: verifier_agree=true</span>`);
    }} else {{
      badges.push(`<span class="badge badge-warn">${{esc(t.key)}}: verifier_agree=false</span>`);
    }}
  }}

  const cropSelectorHtml = (appState.imageMode === "crop" && hasCrops)
    ? `<div class="crop-selector" aria-label="Available cropped regions">
        ${{crops.map(cr => `<button type="button" class="crop-chip ${{cr.cropId === activeCrop.cropId ? "active" : ""}}" data-crop-id="${{esc(cr.cropId)}}">${{esc(cr.region)}} (${{esc(cr.cropId)}})</button>`).join("")}}
      </div>`
    : "";

  let wellContent = "";
  if (appState.imageMode === "crop" && activeCrop) {{
    wellContent = `<img id="scanPreviewImg" src="${{esc(activeCrop.path)}}" alt="Deskewed crop ${{esc(activeCrop.cropId)}} for ${{esc(record.id)}}">`;
  }} else if (isScanLike && origSrc) {{
    wellContent = `<img id="scanPreviewImg" src="${{esc(origSrc)}}" alt="Scanned invoice ${{esc(record.id)}}">`;
  }} else {{
    wellContent = buildFallbackHtml(record, "This legacy fixture trace has no rendered PNG scan in scans/. Metadata parsed from trace outputs is shown below.");
  }}

  const oracleRows = activeTracks().map(t => {{
    const c = record.tracks[t.key];
    const m = record.metas[t.key];
    if (!c || !m) return "";
    const statusBadge = m.silentLie
      ? `<span class="badge badge-err">SILENT LIE</span>`
      : (m.verifierAgree ? `<span class="badge badge-ok">AGREE</span>` : `<span class="badge badge-warn">MISMATCH</span>`);
    const hashChip = m.oracleVerified === true
      ? `<span class="badge badge-ok">sha256 ok</span>`
      : (m.oracleVerified === false ? `<span class="badge badge-err">sha256 FAIL</span>` : "");
    return `<div class="oracle-row">
      <span><strong>${{esc(t.label)}}</strong> &rarr; <code>${{esc(c.verdict || "UNKNOWN")}}</code></span>
      <span style="display:inline-flex;gap:6px;flex-wrap:wrap">${{hashChip}}${{statusBadge}}</span>
    </div>`;
  }}).join("");

  const expectedSummary = primaryMeta && primaryMeta.expectedVerdict
    ? `Expected: ${{primaryMeta.expectedVerdict}}${{primaryMeta.expectedTotal !== null ? " • " + primaryMeta.expectedTotal : ""}}`
    : "";

  return `<section class="panel" aria-label="Invoice scan preview">
    <div class="panel-head">
      <h2 class="panel-title">Scan <code>${{esc(record.id)}}</code></h2>
      <div class="seg-group" role="group" aria-label="Scan view toggle">
        <button type="button" class="seg-btn ${{appState.imageMode === "original" ? "active" : ""}}" data-img-mode="original">Original Scan</button>
        <button type="button" class="seg-btn ${{appState.imageMode === "crop" ? "active" : ""}}" data-img-mode="crop" ${{hasCrops ? "" : "disabled"}} title="${{hasCrops ? "View deskewed/cropped PNG from tool span" : "No deskew_and_crop_region crop referenced in this case"}}">Deskewed / Crop${{hasCrops ? ` (${{crops.length}})` : ""}}</button>
      </div>
    </div>
    ${{badges.length ? `<div class="badge-row">${{badges.join("")}}</div>` : ""}}
    ${{cropSelectorHtml}}
    <div class="scan-well" id="scanWell">${{wellContent}}</div>
    <div class="oracle-strip">
      <div class="oracle-head">
        <span>Verification check</span>
        <span>${{esc(expectedSummary)}}</span>
      </div>
      <div class="oracle-rows">${{oracleRows}}</div>
    </div>
  </section>`;
}}

function displaySpanTitle(span) {{
  const raw = String(span.name || span.op || "span");
  if (span.op === "gen_ai.execute_tool" && raw.startsWith("execute_tool ")) {{
    return raw.slice("execute_tool ".length);
  }}
  if (span.op === "gen_ai.invoke_agent" && raw.startsWith("invoke_agent ")) {{
    return raw.slice("invoke_agent ".length);
  }}
  if (span.op === "gen_ai.chat" && raw.startsWith("chat ")) {{
    return raw.slice("chat ".length);
  }}
  if (span.op === "invoiceguard.verify" && raw.startsWith("verify ")) {{
    return raw.slice("verify ".length);
  }}
  return raw;
}}

function opMeta(span) {{
  const op = span.op || "";
  if (op === "gen_ai.invoke_agent") return {{ short: "invoke_agent", cls: "agent" }};
  if (op === "gen_ai.chat") return {{ short: "chat", cls: "chat" }};
  if (op === "invoiceguard.verify") return {{ short: "verify", cls: "verify" }};
  return {{ short: "execute_tool", cls: "tool" }};
}}

function barTone(span, outcome) {{
  const attrs = span.attributes || {{}};
  if (span.status === "error" || span.status === "internal_error" || attrs["invoice.silent_lie"] === true || outcome === "schema_error" || outcome === "error") {{
    return "err";
  }}
  if (outcome === "math_mismatch" || outcome === "escalated") return "warn";
  return opMeta(span).cls;
}}

function buildAttrCards(span, outcome) {{
  const attrs = span.attributes || {{}};
  const preferredKeys = [
    "invoiceguard.release",
    "gen_ai.request.model",
    "gen_ai.provider.name",
    "gen_ai.conversation.id",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.total_tokens",
    "gen_ai.tool.name",
    "tool.outcome",
    "error.type",
    "invoice.failure_class",
    "invoice.skew_deg",
    "invoice.dpi",
    "invoice.agent_claimed_clean",
    "invoice.verifier_agree",
    "invoice.silent_lie",
    "invoice.oracle_sha256_verified",
    "invoice.expected_verdict",
    "invoice.agent_verdict"
  ];
  const pairs = [];
  if (outcome && !attrs["tool.outcome"]) pairs.push(["tool.outcome (derived)", outcome]);
  for (const k of preferredKeys) {{
    if (attrs[k] !== undefined && attrs[k] !== null && attrs[k] !== "") {{
      pairs.push([k, typeof attrs[k] === "object" ? JSON.stringify(attrs[k]) : String(attrs[k])]);
    }}
  }}
  if (!pairs.length) {{
    pairs.push(["span.op", span.op || "unknown"], ["span.status", span.status || "ok"]);
  }}
  return `<div class="attr-grid">${{pairs.map(([k, v]) =>
    `<div class="attr-box"><div class="attr-k">${{esc(k)}}</div><div class="attr-v">${{esc(v)}}</div></div>`
  ).join("")}}</div>`;
}}

function renderWaterfallPanel(record) {{
  const tracks = activeTracks();
  let maxDur = 1;
  for (const t of tracks) {{
    const c = record.tracks[t.key];
    if (c && Number(c.duration_ms) > maxDur) maxDur = Number(c.duration_ms);
    if (c && Array.isArray(c.spans)) {{
      for (const sp of c.spans) {{
        const endVal = Number(sp.end_ms || (Number(sp.start_ms || 0) + Number(sp.duration_ms || 0)));
        if (endVal > maxDur) maxDur = endVal;
      }}
    }}
  }}

  const blocks = tracks.map(t => {{
    const c = record.tracks[t.key];
    if (!c) {{
      return `<div class="release-block">
        <div class="release-head">
          <span class="release-name">${{esc(t.label)}}</span>
          <span class="badge">not in trace</span>
        </div>
        <div class="release-metrics">This scan/case was not recorded in <code>${{esc(t.label)}}</code>.</div>
      </div>`;
    }}
    const m = record.metas[t.key];
    const headBadge = m.silentLie
      ? `<span class="badge badge-err">SILENT LIE</span>`
      : (m.verifierAgree ? `<span class="badge badge-ok">PASS</span>` : `<span class="badge badge-warn">MISS</span>`);

    const spanRows = (c.spans || []).map((sp, idx) => {{
      const start = Math.max(0, Number(sp.start_ms || 0));
      const dur = Math.max(0, Number(sp.duration_ms || 0));
      const leftPct = Math.min(99, (start / maxDur) * 100);
      const widthPct = Math.min(100 - leftPct, Math.max(1.2, (dur / maxDur) * 100));
      const meta = opMeta(sp);
      const outcome = extractSpanOutcome(sp);
      const tone = barTone(sp, outcome);
      const isChild = Boolean(sp.parent_span_id);
      const spanKey = `${{t.key}}::${{record.id}}::${{idx}}`;
      const isOpen = appState.expandedSpanKey === spanKey;
      const attrs = sp.attributes || {{}};
      const outParsed = safeJsonParse(attrs["gen_ai.tool.output"]);
      const rawCrop = attrs["invoice.crop_id"] || (outParsed && outParsed.crop_id) || null;
      const cropId = (typeof rawCrop === "string" && SAFE_ID_RE.test(rawCrop.replace(/\\.png$/i, "")))
        ? rawCrop.replace(/\\.png$/i, "")
        : null;

      const tags = [`<span class="op-tag">${{esc(sp.op || "")}}</span>`];
      if (outcome && sp.op === "gen_ai.execute_tool") {{
        tags.push(`<span class="outcome-pill outcome-${{esc(outcome)}}">${{esc(outcome)}}</span>`);
      }} else if (sp.op === "invoiceguard.verify" && attrs["invoice.silent_lie"] === true) {{
        tags.push(`<span class="outcome-pill outcome-error">silent_lie</span>`);
      }} else if (sp.op === "invoiceguard.verify" && attrs["invoice.verifier_agree"] === true) {{
        tags.push(`<span class="outcome-pill outcome-ok">agree</span>`);
      }}
      if (sp.status === "error" || sp.status === "internal_error") {{
        if (outcome !== "schema_error" && outcome !== "error") {{
          tags.push(`<span class="outcome-pill outcome-error">${{esc(sp.status)}}</span>`);
        }}
      }}

      const drawerHtml = isOpen
        ? `<div class="span-drawer">
            ${{cropId ? `<div class="drawer-actions"><button type="button" class="btn btn-primary" data-preview-crop="${{esc(cropId)}}">Preview crop ${{esc(cropId)}}</button></div>` : ""}}
            ${{buildAttrCards(sp, outcome)}}
            <pre class="json-view">${{esc(JSON.stringify(sp, null, 2))}}</pre>
          </div>`
        : "";

      return `<div class="span-item ${{isOpen ? "open" : ""}}">
        <button type="button" class="span-btn" data-span-key="${{esc(spanKey)}}" aria-expanded="${{isOpen ? "true" : "false"}}">
          <div class="span-info ${{isChild ? "child" : ""}}">
            <div class="span-top">
              <span class="op-dot op-${{tone === "err" ? "err" : meta.cls}}" aria-hidden="true"></span>
              <span class="span-name" title="${{esc(sp.name)}}">${{esc(displaySpanTitle(sp))}}</span>
            </div>
            <div class="span-tags">${{tags.join("")}}</div>
          </div>
          <div class="bar-track" aria-hidden="true">
            <div class="bar bar-${{tone}}" style="left:${{leftPct.toFixed(2)}}%;width:${{widthPct.toFixed(2)}}%"></div>
          </div>
          <div class="dur">${{esc(formatDuration(dur))}}</div>
        </button>
        ${{drawerHtml}}
      </div>`;
    }}).join("");

    return `<div class="release-block">
      <div class="release-head">
        <span class="release-name">${{esc(t.label)}} <span class="badge">${{esc(t.data.model || "model")}}</span></span>
        <span style="display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap">
          <span class="badge">${{esc(c.verdict || "UNKNOWN")}}</span>
          ${{headBadge}}
        </span>
      </div>
      <div class="release-metrics">
        <span>Tokens: <b>${{Number(c.total_tokens || 0).toLocaleString()}}</b> (in ${{Number(c.input_tokens || 0).toLocaleString()}} / out ${{Number(c.output_tokens || 0).toLocaleString()}})</span>
        <span>Tools: <b>${{Number(c.tool_calls || 0)}}</b> (dupes: <b>${{Number(c.duplicate_tool_calls || 0)}}</b>)</span>
        <span>Duration: <b>${{esc(formatDuration(c.duration_ms || 0))}}</b></span>
        <span>Caught: <b>${{esc((c.discrepancies_found || []).join(", ") || "none")}}</b></span>
      </div>
      <div class="axis-row" aria-hidden="true">
        <span>Span / Operation</span>
        <div class="axis-ticks">
          <span>0</span>
          <span>${{esc(formatDuration(maxDur * 0.25))}}</span>
          <span>${{esc(formatDuration(maxDur * 0.5))}}</span>
          <span>${{esc(formatDuration(maxDur * 0.75))}}</span>
          <span>${{esc(formatDuration(maxDur))}}</span>
        </div>
        <span style="text-align:right">Duration</span>
      </div>
      <div class="span-list">${{spanRows || '<div class="empty-box" style="padding:16px">No spans recorded for this case.</div>'}}</div>
    </div>`;
  }}).join("");

  return `<section class="panel" aria-label="Release comparison waterfall">
    <div class="panel-head">
      <h2 class="panel-title">Release Comparison Waterfall</h2>
      <span class="op-tag">Click any span to expand attributes</span>
    </div>
    <div class="legend" aria-hidden="true">
      <span class="legend-item"><span class="op-dot op-agent"></span>gen_ai.invoke_agent</span>
      <span class="legend-item"><span class="op-dot op-chat"></span>gen_ai.chat</span>
      <span class="legend-item"><span class="op-dot op-tool"></span>gen_ai.execute_tool</span>
      <span class="legend-item"><span class="op-dot op-verify"></span>invoiceguard.verify</span>
      <span class="legend-item"><span class="op-dot op-err"></span>error / silent_lie</span>
    </div>
    <div class="releases-wrap">${{blocks}}</div>
  </section>`;
}}

function wireExplorerEvents(record) {{
  const root = document.getElementById("contentRoot");

  root.querySelectorAll("button[data-img-mode]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      if (btn.disabled) return;
      appState.imageMode = btn.dataset.imgMode;
      renderApp();
    }});
  }});

  root.querySelectorAll("button[data-crop-id]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedCropId = btn.dataset.cropId;
      appState.imageMode = "crop";
      renderApp();
    }});
  }});

  root.querySelectorAll("button[data-span-key]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      const k = btn.dataset.spanKey;
      appState.expandedSpanKey = (appState.expandedSpanKey === k) ? null : k;
      renderApp();
    }});
  }});

  root.querySelectorAll("button[data-preview-crop]").forEach(btn => {{
    btn.addEventListener("click", evt => {{
      evt.stopPropagation();
      appState.selectedCropId = btn.dataset.previewCrop;
      appState.imageMode = "crop";
      renderApp();
      const well = document.getElementById("scanWell");
      if (well && well.scrollIntoView) well.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
    }});
  }});

  const img = document.getElementById("scanPreviewImg");
  if (img) {{
    img.addEventListener("error", () => {{
      const well = document.getElementById("scanWell");
      if (!well) return;
      const reason = appState.imageMode === "crop"
        ? "Referenced crop PNG was not found in scans/crops/. Run the hybrid_v2 pipeline to generate crop assets."
        : "Rendered scan PNG was not found in scans/. Run scan_renderer.py or verify relative asset paths.";
      well.innerHTML = buildFallbackHtml(record, reason);
    }});
  }}
}}

function renderApp() {{
  renderBanner();
  const allRecords = buildCaseIndex();
  const filtered = filterRecords(allRecords, appState.activeFilter);
  renderKPIs(filtered);

  if (!filtered.some(r => r.id === appState.selectedId)) {{
    appState.selectedId = filtered.length ? filtered[0].id : null;
  }}

  renderFiltersAndCases(allRecords, filtered);

  const root = document.getElementById("contentRoot");
  if (!allRecords.length) {{
    root.innerHTML = `<div class="empty-box">
      <h2>No trace data loaded</h2>
      <p>Point this viewer at any InvoiceGuard JSON trace file using <strong>Load v1 JSON</strong>, <strong>Load v2 JSON</strong>, or <strong>Load L4 JSON</strong> in the header.</p>
    </div>`;
    return;
  }}

  if (!filtered.length) {{
    root.innerHTML = `<div class="empty-box">
      <h2>No cases match filter <code>${{esc(appState.activeFilter)}}</code></h2>
      <p>Try resetting the filter to inspect all loaded scans and spans.</p>
      <button type="button" class="btn btn-primary" id="resetFilterBtn">Reset filter</button>
    </div>`;
    const resetBtn = document.getElementById("resetFilterBtn");
    if (resetBtn) {{
      resetBtn.addEventListener("click", () => {{
        appState.activeFilter = "all";
        renderApp();
      }});
    }}
    return;
  }}

  const activeRecord = filtered.find(r => r.id === appState.selectedId) || filtered[0];
  root.innerHTML = `<div class="explorer">${{renderScanPanel(activeRecord)}}${{renderWaterfallPanel(activeRecord)}}</div>`;
  wireExplorerEvents(activeRecord);
}}

function attachFileLoader(inputId, slotKey) {{
  const input = document.getElementById(inputId);
  if (!input) return;
  input.addEventListener("change", () => {{
    const file = input.files && input.files[0];
    if (!file) return;
    file.text().then(txt => {{
      const parsed = JSON.parse(txt);
      if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.cases)) {{
        throw new Error("Expected a trace JSON object containing a 'cases' array.");
      }}
      appState[slotKey] = parsed;
      appState.expandedSpanKey = null;
      appState.selectedCropId = null;
      showError("");
      renderApp();
    }}).catch(err => {{
      showError(`Could not load ${{file.name}}: ${{err.message || err}}`);
    }}).finally(() => {{
      input.value = "";
    }});
  }});
}}

attachFileLoader("fileV1", "v1");
attachFileLoader("fileV2", "v2");
attachFileLoader("fileL4", "l4");

document.getElementById("clearL4").addEventListener("click", () => {{
  appState.l4 = null;
  appState.expandedSpanKey = null;
  renderApp();
}});

renderApp();
</script>
</body>
</html>
"""


def build_vision_demo_html(traces_dir: Path, scans_dir: Path, out_path: Path) -> Path:
    """Build a self-contained, GitHub-Pages-ready ``demo/index.html``.

    Parameters
    ----------
    traces_dir:
        Directory containing InvoiceGuard trace JSON files (multimodal or legacy).
    scans_dir:
        Directory containing rendered ``scan_XX.png`` files, optional ``manifest.json``,
        and optional ``crops/*.png`` files. ``oracle_sealed.json`` is never read.
    out_path:
        Output HTML file path (parent directories are created if missing).
    """
    traces_path = Path(traces_dir)
    scans_path = Path(scans_dir)
    target_path = Path(out_path)

    v1, v2, openweight, source_kind = select_trace_tracks(traces_path)
    banner_class, banner_text = _compute_banner_state(v1, v2, openweight)

    try:
        rel_scans = os.path.relpath(scans_path, target_path.parent).replace("\\", "/")
    except ValueError:
        rel_scans = "../scans"
    if not rel_scans:
        rel_scans = "."

    state: dict[str, Any] = {
        "sourceKind": source_kind,
        "scansRel": rel_scans,
        "scanManifest": _load_public_scan_manifest(scans_path),
        "availableCrops": _discover_crop_files(scans_path),
        "v1": v1,
        "v2": v2,
        "l4": openweight,
    }

    page = _render_html(state, banner_class, banner_text)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(page, encoding="utf-8")
    return target_path


if __name__ == "__main__":
    pkg_root = Path(__file__).resolve().parent.parent
    result = build_vision_demo_html(
        traces_dir=pkg_root / "traces_out",
        scans_dir=pkg_root / "scans",
        out_path=pkg_root / "demo" / "index.html",
    )
    print(f"Built InvoiceGuard demo: {result}")
