"""Self-contained interactive HTML trace & scan explorer generator for InvoiceGuard.

Generates a zero-dependency, light-only Swiss-editorial observability workbench
(``demo/index.html``) suitable for GitHub Pages with:
- 56px single-row top bar + native ``popover="auto"`` JSON importer
- 3-column desktop workbench (Scan Queue | Document Viewer | Release Comparison Waterfall)
- Default selection of ``scan_09`` (flagship 1.0.0-vision silent lie vs 2.0.0-hybrid catch)
- Tabular Span Attribute Inspector + ``<details>`` raw JSON disclosure
- Zero external CDN/font URLs and zero ``http://`` / ``https://`` strings in output

Never reads ``oracle_sealed.json``.
"""

from __future__ import annotations

import base64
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

# Base64-encoded inline SVG favicon (avoids plaintext http:// in HTML while preventing 404s)
_FAVICON_SVG = (
    "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\">"
    "<rect width=\"24\" height=\"24\" rx=\"5\" fill=\"#1E3A5F\"/>"
    "<path d=\"M12 4.5l6.5 2.4v4.8c0 4-2.8 6.5-6.5 7.3-3.7-.8-6.5-3.3-6.5-7.3V6.9L12 4.5z\" "
    "stroke=\"#FFFFFF\" stroke-width=\"1.8\" stroke-linejoin=\"round\"/>"
    "<path d=\"M8.5 12h2l1.2-2.4 1.6 4.8 1.2-2.4h1.3\" "
    "stroke=\"#FFFFFF\" stroke-width=\"1.6\" stroke-linecap=\"round\" stroke-linejoin=\"round\"/>"
    "</svg>"
)
_FAVICON_DATA_URI = "data:image/svg+xml;base64," + base64.b64encode(_FAVICON_SVG.encode("utf-8")).decode("ascii")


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


def select_trace_tracks(
    traces_dir: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, str]:
    """Select (v1, v2, openweight_l4, source_kind) following strict live-first priority."""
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


def _compute_status_pill(
    v1: dict[str, Any] | None,
    v2: dict[str, Any] | None,
    openweight: dict[str, Any] | None,
) -> tuple[str, str, str]:
    loaded = [t for t in (v1, v2, openweight) if t is not None]
    if not loaded:
        return ("status-empty", "Empty · 0 runs", "No trace JSON files loaded.")
    total_runs = sum(len(t.get("cases", [])) for t in loaded)
    modes = [str(t.get("mode", "dry-run")) for t in loaded]
    if all(m == "live" for m in modes):
        return (
            "status-live",
            f"Live · {total_runs} runs",
            "LIVE TRACE DATA — Recorded from real model usage and Sentry SDK 3.x instrumentation.",
        )
    if any(m == "live" for m in modes):
        return (
            "status-dry",
            f"DRY-RUN SAMPLE · {total_runs} runs",
            "Mixed live and offline dry-run tracks loaded; non-live spans use simulated estimates.",
        )
    return (
        "status-dry",
        f"DRY-RUN SAMPLE · {total_runs} runs",
        "DRY-RUN SAMPLE — Offline simulated tokens and timings (NOT live model or Sentry metrics).",
    )


def _json_for_script(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _render_html(state: dict[str, Any], status_cls: str, status_label: str, status_title: str) -> str:
    embedded = _json_for_script(state)
    title_text = html.escape("InvoiceGuard — Sentry SDK 3.x Agent Tracing Viewer")
    safe_status_cls = html.escape(status_cls)
    safe_status_label = html.escape(status_label)
    safe_status_title = html.escape(status_title)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline';">
<title>{title_text}</title>
<link rel="icon" href="{_FAVICON_DATA_URI}">
<style>
  :root {{
    color-scheme: light;
    --bg: #F7F8FA;
    --panel: #FFFFFF;
    --mat: #F1F5F9;
    --active: #EEF2F7;
    --hover: #F3F6FA;
    --border: #E2E8F0;
    --border-strong: #CBD5E1;
    --ink: #0F172A;
    --ink-2: #334155;
    --ink-muted: #526071;
    --accent: #1E3A5F;
    --accent-hover: #162D4B;
    --accent-soft: #EEF2F7;
    --ok-ink: #166534;
    --ok-bg: #ECFDF5;
    --ok-border: #BBF7D0;
    --err-ink: #991B1B;
    --err-bg: #FEF2F2;
    --err-border: #FECACA;
    --warn-ink: #92400E;
    --warn-bg: #FFFBEB;
    --warn-border: #FDE68A;
    --bar-agent: #1E3A5F;
    --bar-chat: #3B6E9C;
    --bar-tool: #64748B;
    --bar-verify: #15803D;
    --bar-err: #B91C1C;
    --bar-warn: #B45309;
    --radius: 8px;
    --radius-sm: 6px;
    --font-sans: "Segoe UI", system-ui, -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif;
    --font-mono: "Cascadia Code", "SFMono-Regular", ui-monospace, Menlo, Consolas, monospace;
    --fs-base: 14px;
    --fs-title: 17px;
    --fs-h2: 16px;
  }}

  *, *::before, *::after {{ box-sizing: border-box; }}
  [hidden] {{ display: none !important; }}
  ::selection {{ background: #DBEAFE; color: var(--ink); }}

  html, body {{
    margin: 0;
    padding: 0;
    min-height: 100%;
    overflow-x: hidden;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: var(--fs-base);
    line-height: 1.45;
    -webkit-font-smoothing: antialiased;
  }}

  button, input, select, summary {{ font: inherit; color: inherit; }}

  button:focus-visible,
  select:focus-visible,
  summary:focus-visible,
  label.btn:focus-within {{
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }}

  /* 56px single-row top bar */
  .topbar {{
    position: sticky;
    top: 0;
    z-index: 30;
    min-height: 56px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding: 6px 20px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
  }}

  .brand-group {{
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
    flex-shrink: 0;
  }}

  .brand-mark {{
    width: 32px;
    height: 32px;
    border-radius: var(--radius-sm);
    background: var(--accent);
    color: #FFFFFF;
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }}

  .brand-name {{
    margin: 0;
    font-size: var(--fs-title);
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--ink);
    white-space: nowrap;
  }}

  .status-pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    padding: 0 10px;
    border-radius: 999px;
    border: 1px solid var(--border-strong);
    font-size: var(--fs-base);
    font-weight: 600;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }}

  .status-dot {{
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex-shrink: 0;
  }}

  .status-live {{ background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok-ink); }}
  .status-live .status-dot {{ background: var(--bar-verify); }}
  .status-dry {{ background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn-ink); }}
  .status-dry .status-dot {{ background: var(--bar-warn); }}
  .status-empty {{ background: var(--mat); border-color: var(--border-strong); color: var(--ink-2); }}
  .status-empty .status-dot {{ background: var(--ink-muted); }}

  .topbar-kpis {{
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
    overflow: hidden;
    font-size: var(--fs-base);
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}

  .kpi-item {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    white-space: nowrap;
  }}

  .kpi-item b {{ color: var(--ink); font-weight: 700; }}
  .kpi-item.is-err {{ color: var(--err-ink); font-weight: 600; }}
  .kpi-item.is-ok {{ color: var(--ok-ink); font-weight: 600; }}
  .kpi-item.is-warn {{ color: var(--warn-ink); font-weight: 600; }}

  .kpi-sep {{
    width: 1px;
    height: 16px;
    background: var(--border-strong);
    flex-shrink: 0;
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
    background: var(--panel);
    color: var(--ink);
    font-size: var(--fs-base);
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    transition: background-color 120ms ease, border-color 120ms ease;
  }}

  .btn:hover {{ background: var(--hover); border-color: var(--accent); }}
  .btn:disabled {{ opacity: 0.48; cursor: not-allowed; }}

  .btn-primary {{
    background: var(--accent);
    border-color: var(--accent);
    color: #FFFFFF;
  }}

  .btn-primary:hover {{ background: var(--accent-hover); border-color: var(--accent-hover); }}

  .btn-quiet {{
    background: var(--bg);
    border-color: var(--border);
    color: var(--ink-2);
  }}

  .btn-quiet:hover {{ background: var(--active); color: var(--ink); border-color: var(--border-strong); }}

  .btn-file {{ position: relative; }}
  .btn-file input[type="file"] {{
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
  }}

  /* Native popover menu */
  .import-popover {{
    position: fixed;
    inset: auto;
    top: 60px;
    right: 20px;
    margin: 0;
    padding: 14px;
    width: min(300px, calc(100vw - 24px));
    background: var(--panel);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius);
    box-shadow: 0 12px 32px rgba(15, 23, 42, 0.14), 0 2px 6px rgba(15, 23, 42, 0.06);
    color: var(--ink);
    display: none;
    flex-direction: column;
    gap: 10px;
  }}

  .import-popover:is(:popover-open, .\\:popover-open),
  .import-popover.is-open {{
    display: flex;
  }}

  .popover-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}

  .popover-title {{
    margin: 0;
    font-size: var(--fs-base);
    font-weight: 700;
    color: var(--ink);
  }}

  .popover-copy {{
    margin: 0;
    font-size: var(--fs-base);
    color: var(--ink-muted);
  }}

  .popover-actions {{
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}

  .popover-actions .btn {{ width: 100%; justify-content: flex-start; }}

  .notice {{
    margin: 12px 20px 0;
    padding: 10px 14px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--err-border);
    background: var(--err-bg);
    color: var(--err-ink);
    font-size: var(--fs-base);
    font-weight: 500;
    display: none;
  }}

  .notice.visible {{ display: block; }}

  /* Mobile / tablet KPI summary strip (hidden on desktop) */
  .mobile-kpis {{
    display: none;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 14px;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    font-size: var(--fs-base);
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
  }}

  /* 3-Column Swiss Workbench */
  .workbench {{
    display: grid;
    grid-template-columns: 248px minmax(340px, 0.92fr) minmax(420px, 1.15fr);
    min-height: calc(100vh - 102px);
    background: var(--bg);
  }}

  /* Column 1: Scan Queue Rail */
  .queue-rail {{
    background: var(--panel);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    min-width: 0;
    max-height: calc(100vh - 56px);
    position: sticky;
    top: 56px;
  }}

  .queue-controls {{
    padding: 12px 12px 10px;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}

  .queue-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}

  .pane-h2 {{
    margin: 0;
    font-size: var(--fs-h2);
    font-weight: 700;
    letter-spacing: -0.015em;
    color: var(--ink);
  }}

  .queue-count {{
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    color: var(--ink-muted);
    font-variant-numeric: tabular-nums;
  }}

  .seg {{
    display: grid;
    grid-auto-flow: column;
    grid-auto-columns: 1fr;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--bg);
    overflow: hidden;
  }}

  .seg-inline {{
    display: inline-flex;
    flex-wrap: nowrap;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--bg);
    overflow: hidden;
    flex-shrink: 0;
  }}

  .seg-btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
    border: none;
    border-right: 1px solid var(--border);
    background: transparent;
    color: var(--ink-2);
    font-size: var(--fs-base);
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: background-color 120ms ease, color 120ms ease;
  }}

  .seg-btn:last-child {{ border-right: none; }}
  .seg-btn:hover {{ background: var(--hover); color: var(--ink); }}
  .seg-btn.active {{ background: var(--panel); color: var(--ink); font-weight: 700; }}
  .seg-btn:disabled {{ opacity: 0.45; cursor: not-allowed; }}

  .class-select {{
    width: 100%;
    min-height: 44px;
    padding: 0 10px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--panel);
    color: var(--ink);
    font-size: var(--fs-base);
    cursor: pointer;
  }}

  .queue-list {{
    padding: 8px;
    display: flex;
    flex-direction: column;
    gap: 2px;
    overflow-y: auto;
    flex: 1;
    scrollbar-width: thin;
    scrollbar-color: var(--border-strong) transparent;
  }}

  .queue-row {{
    width: 100%;
    min-height: 52px;
    padding: 8px 10px;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--ink);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    text-align: left;
    cursor: pointer;
    transition: background-color 120ms ease, border-color 120ms ease;
  }}

  .queue-row:hover {{ background: var(--hover); }}
  .queue-row.active {{
    background: var(--active);
    border-color: var(--border-strong);
  }}

  .queue-meta {{
    display: flex;
    flex-direction: column;
    min-width: 0;
  }}

  .queue-id {{
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    font-weight: 700;
    color: var(--ink);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}

  .queue-cls {{
    font-size: var(--fs-base);
    color: var(--ink-muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}

  .queue-status {{
    font-size: var(--fs-base);
    font-weight: 600;
    white-space: nowrap;
    flex-shrink: 0;
  }}

  .st-ok {{ color: var(--ok-ink); }}
  .st-err {{ color: var(--err-ink); }}
  .st-warn {{ color: var(--warn-ink); }}
  .st-muted {{ color: var(--ink-muted); }}

  /* Column 2: Document Viewer */
  .scan-pane {{
    background: var(--mat);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    min-width: 0;
  }}

  .scan-sticky {{
    position: sticky;
    top: 56px;
    display: flex;
    flex-direction: column;
  }}

  .pane-head {{
    padding: 12px 18px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px 12px;
  }}

  .scan-heading {{
    min-width: 0;
  }}

  .scan-sub {{
    margin: 2px 0 0;
    font-size: var(--fs-base);
    color: var(--ink-muted);
    font-variant-numeric: tabular-nums;
  }}

  .crop-bar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 8px 18px;
    background: var(--bg);
    border-bottom: 1px solid var(--border);
  }}

  .chip-btn {{
    min-height: 44px;
    padding: 0 12px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--panel);
    color: var(--ink-2);
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    cursor: pointer;
    white-space: nowrap;
  }}

  .chip-btn:hover {{ background: var(--hover); color: var(--ink); }}
  .chip-btn.active {{ background: var(--accent-soft); border-color: var(--accent); color: var(--ink); font-weight: 700; }}

  .scan-stage {{
    padding: 16px 20px;
    display: flex;
    justify-content: center;
    align-items: flex-start;
    min-height: 280px;
  }}

  .scan-stage img {{
    display: block;
    max-width: 100%;
    max-height: 540px;
    width: auto;
    height: auto;
    border-radius: 4px;
    border: 1px solid var(--border);
    background: #FFFFFF;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
  }}

  .scan-fallback {{
    width: 100%;
    max-width: 480px;
    padding: 20px;
    border-radius: var(--radius);
    border: 1px solid var(--border-strong);
    background: var(--panel);
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
  }}

  .scan-fallback h3 {{
    margin: 0 0 6px;
    font-size: var(--fs-h2);
    color: var(--ink);
  }}

  .scan-fallback p {{
    margin: 0 0 12px;
    color: var(--ink-muted);
    font-size: var(--fs-base);
  }}

  .kv-dl {{
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 6px 14px;
    margin: 0;
    font-size: var(--fs-base);
  }}

  .kv-dl dt {{ color: var(--ink-muted); }}
  .kv-dl dd {{
    margin: 0;
    color: var(--ink);
    font-family: var(--font-mono);
    overflow-wrap: anywhere;
  }}

  .verdict-footer {{
    padding: 6px 18px 10px;
    background: var(--panel);
    border-top: 1px solid var(--border);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-direction: column;
  }}

  .verdict-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px 10px;
    padding: 9px 0;
    border-bottom: 1px solid var(--border);
    font-size: var(--fs-base);
  }}

  .verdict-row:last-child {{ border-bottom: none; }}

  .verdict-left {{
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    color: var(--ink-2);
  }}

  .verdict-left code {{
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    color: var(--ink);
    font-weight: 700;
  }}

  .verdict-right {{
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }}

  .tag {{
    display: inline-flex;
    align-items: center;
    padding: 2px 9px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--bg);
    color: var(--ink-2);
    font-size: var(--fs-base);
    font-weight: 600;
    white-space: nowrap;
  }}

  .tag-ok {{ background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok-ink); }}
  .tag-err {{ background: var(--err-bg); border-color: var(--err-border); color: var(--err-ink); }}
  .tag-warn {{ background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn-ink); }}
  .tag-mono {{ font-family: var(--font-mono); font-weight: 500; }}

  /* Column 3: Release Comparison Waterfall */
  .trace-pane {{
    background: var(--bg);
    display: flex;
    flex-direction: column;
    min-width: 0;
  }}

  .trace-head {{
    padding: 12px 18px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px 12px;
  }}

  .trace-body {{
    padding: 16px 18px 24px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }}

  .legend {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px 16px;
    font-size: var(--fs-base);
    color: var(--ink-muted);
  }}

  .legend-item {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    white-space: nowrap;
  }}

  .swatch {{
    width: 10px;
    height: 10px;
    border-radius: 2px;
    flex-shrink: 0;
  }}
  .sw-agent {{ background: var(--bar-agent); }}
  .sw-chat {{ background: var(--bar-chat); }}
  .sw-tool {{ background: var(--bar-tool); }}
  .sw-verify {{ background: var(--bar-verify); }}
  .sw-warn {{ background: var(--bar-warn); }}
  .sw-err {{ background: var(--bar-err); }}

  .release-card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
  }}

  .release-head {{
    padding: 10px 14px;
    background: var(--bg);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 12px;
  }}

  .release-id {{
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    font-weight: 700;
    color: var(--ink);
  }}

  .release-stats {{
    font-size: var(--fs-base);
    color: var(--ink-muted);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}

  .span-list {{
    padding: 6px 8px 10px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}

  .span-btn {{
    width: 100%;
    min-height: 44px;
    padding: 6px 8px;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    background: transparent;
    display: grid;
    grid-template-columns: minmax(195px, 1.2fr) minmax(96px, 1fr) 76px;
    gap: 10px;
    align-items: center;
    text-align: left;
    cursor: pointer;
    transition: background-color 110ms ease, border-color 110ms ease;
  }}

  .span-btn:hover {{ background: var(--hover); }}
  .span-btn.selected {{ background: var(--active); border-color: var(--border-strong); }}

  .span-label {{
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    color: var(--ink);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}

  .span-label.child {{ padding-left: 14px; color: var(--ink-2); }}
  .span-label.is-err {{ color: var(--err-ink); font-weight: 600; }}
  .span-label.is-ok-verify {{ color: var(--ok-ink); font-weight: 600; }}

  .bar-track {{
    position: relative;
    height: 12px;
    border-radius: 3px;
    background: var(--mat);
    overflow: hidden;
  }}

  .bar {{
    position: absolute;
    top: 0;
    bottom: 0;
    left: var(--bar-left, 0%);
    width: var(--bar-width, 2%);
    min-width: 4px;
    border-radius: 3px;
  }}

  .bar-agent {{ background: var(--bar-agent); }}
  .bar-chat {{ background: var(--bar-chat); }}
  .bar-tool {{ background: var(--bar-tool); }}
  .bar-verify {{ background: var(--bar-verify); }}
  .bar-err {{ background: var(--bar-err); }}
  .bar-warn {{ background: var(--bar-warn); }}

  .span-dur {{
    text-align: right;
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}

  .span-dur.is-err {{ color: var(--err-ink); font-weight: 600; }}
  .span-dur.is-ok-verify {{ color: var(--ok-ink); font-weight: 600; }}

  .axis-note {{
    display: grid;
    grid-template-columns: minmax(195px, 1.2fr) minmax(96px, 1fr) 76px;
    gap: 10px;
    padding: 6px 16px 2px;
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    color: var(--ink-muted);
    font-variant-numeric: tabular-nums;
  }}

  .axis-ends {{
    display: flex;
    justify-content: space-between;
  }}

  /* Inline Span Attribute Inspector (inside active release card) */
  .inspector-inline {{
    margin: 6px 0 4px;
    background: var(--panel);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    overflow: hidden;
  }}

  .inspector-head {{
    padding: 8px 12px;
    background: var(--bg);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}

  .inspector-title {{
    margin: 0;
    font-size: var(--fs-base);
    font-weight: 700;
    color: var(--ink);
  }}

  .inspector-title code {{
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    font-weight: 600;
    color: var(--ink-2);
  }}

  .inspector-body {{
    padding: 0;
  }}

  .attr-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: var(--fs-base);
  }}

  .attr-table th,
  .attr-table td {{
    padding: 5px 12px;
    border-bottom: 1px solid var(--border);
    text-align: left;
    vertical-align: top;
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    overflow-wrap: anywhere;
  }}

  .attr-table th {{
    width: 48%;
    font-weight: 500;
    color: var(--ink-muted);
    background: var(--panel);
    overflow-wrap: break-word;
    word-break: normal;
  }}

  .attr-table td {{
    color: var(--ink);
    font-weight: 600;
  }}

  .attr-table tr.is-lie td {{
    color: var(--err-ink);
    background: var(--err-bg);
  }}

  .attr-table tr.is-lie th {{
    color: var(--err-ink);
    background: var(--err-bg);
  }}

  .attr-table tr:last-child th,
  .attr-table tr:last-child td {{ border-bottom: none; }}

  .inspector-actions {{
    padding: 10px 14px;
    border-top: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
  }}

  .raw-disclosure {{
    border-top: 1px solid var(--border);
  }}

  .raw-disclosure summary {{
    min-height: 44px;
    padding: 0 14px;
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: var(--fs-base);
    font-weight: 600;
    color: var(--ink-2);
    cursor: pointer;
    background: var(--bg);
    list-style: none;
  }}

  .raw-disclosure summary:hover {{ background: var(--hover); color: var(--ink); }}

  pre.json-pre {{
    margin: 0;
    padding: 12px 14px;
    background: #F8FAFC;
    border-top: 1px solid var(--border);
    color: var(--ink);
    font-family: var(--font-mono);
    font-size: var(--fs-base);
    line-height: 1.45;
    overflow-x: auto;
    max-height: 320px;
  }}

  .empty-state {{
    padding: 28px 20px;
    text-align: center;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    color: var(--ink-2);
  }}

  .empty-state h2 {{ margin: 0 0 8px; font-size: var(--fs-h2); color: var(--ink); }}
  .empty-state p {{ margin: 0 auto 14px; max-width: 520px; color: var(--ink-muted); }}

  footer {{
    padding: 12px 20px;
    background: var(--panel);
    border-top: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 6px 16px;
    font-size: var(--fs-base);
    color: var(--ink-muted);
  }}

  /* Tablet: 768px - 1119px */
  @media (max-width: 1119px) {{
    .topbar-kpis {{ display: none; }}
    .mobile-kpis {{ display: flex; }}

    .workbench {{
      grid-template-columns: minmax(0, 0.92fr) minmax(0, 1.08fr);
      grid-template-rows: auto 1fr;
    }}

    .queue-rail {{
      grid-column: 1 / -1;
      position: static;
      max-height: none;
      border-right: none;
      border-bottom: 1px solid var(--border);
    }}

    .queue-controls {{
      flex-direction: row;
      flex-wrap: wrap;
      align-items: center;
      padding: 10px 16px;
    }}

    .queue-controls .seg {{ flex: 0 0 auto; }}
    .queue-controls .class-select {{ width: auto; min-width: 210px; }}

    .queue-list {{
      flex-direction: row;
      overflow-x: auto;
      overflow-y: hidden;
      padding: 8px 16px 12px;
      gap: 8px;
    }}

    .queue-row {{
      width: auto;
      min-width: 185px;
      flex-shrink: 0;
      border-color: var(--border);
      background: var(--bg);
    }}
  }}

  /* Mobile: <= 767px (390px & 360px clean stack) */
  @media (max-width: 767px) {{
    .topbar {{
      padding: 8px 12px;
      gap: 8px;
      flex-wrap: wrap;
    }}

    .brand-group {{ gap: 8px; }}
    .status-pill {{ padding: 0 8px; }}

    .workbench {{
      grid-template-columns: 1fr;
    }}

    .scan-pane {{
      border-right: none;
      border-bottom: 1px solid var(--border);
    }}

    .scan-sticky {{ position: static; }}

    .pane-head, .trace-head {{ padding: 12px 14px; }}
    .scan-stage {{ padding: 14px; min-height: 240px; }}
    .verdict-footer {{ padding: 12px 14px; }}
    .trace-body {{ padding: 12px 14px 20px; }}
    .axis-note {{ display: none; }}

    .span-btn {{
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 6px 10px;
    }}

    .bar-track {{ grid-column: 1 / -1; height: 10px; }}
    .span-dur {{ grid-row: 1; grid-column: 2; }}

    .attr-table tbody,
    .attr-table tr {{
      display: block;
      width: 100%;
    }}

    .attr-table tr {{
      padding: 9px 12px;
      border-bottom: 1px solid var(--border);
    }}

    .attr-table tr:last-child {{ border-bottom: none; }}

    .attr-table th,
    .attr-table td {{
      display: block;
      width: 100%;
      padding: 0;
      border-bottom: none;
    }}

    .attr-table tr.is-lie {{
      background: var(--err-bg);
    }}

    .attr-table th {{
      margin-bottom: 2px;
    }}

    .import-popover {{
      right: 12px;
      left: 12px;
      width: auto;
    }}

    footer {{ padding: 12px 14px; }}
  }}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand-group">
    <div class="brand-mark" aria-hidden="true">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M12 3l8 3v6c0 5-3.4 8.2-8 9-4.6-.8-8-4-8-9V6l8-3z"></path>
        <path d="M7.5 12h2.2l1.6-3 2.1 6 1.6-3h1.5"></path>
      </svg>
    </div>
    <h1 class="brand-name">InvoiceGuard</h1>
    <span id="statusPill" class="status-pill {safe_status_cls}" title="{safe_status_title}">
      <span class="status-dot" aria-hidden="true"></span>
      <span id="statusText">{safe_status_label}</span>
    </span>
  </div>

  <div id="topbarKpis" class="topbar-kpis" aria-label="Live trace metrics"></div>

  <button type="button" class="btn" id="importBtn" popovertarget="importPopover" aria-controls="importPopover" aria-expanded="false">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M12 15V3"></path>
      <path d="M7 10l5 5 5-5"></path>
      <path d="M4 19h16"></path>
    </svg>
    <span>Import JSON</span>
  </button>
</header>

<div id="importPopover" class="import-popover" popover="auto" role="dialog" aria-label="Import local trace JSON">
  <div class="popover-head">
    <h2 class="popover-title">Import trace JSON</h2>
    <button type="button" class="btn btn-quiet" id="closePopoverBtn" aria-label="Close import menu">Close</button>
  </div>
  <p class="popover-copy">Inspect any local InvoiceGuard trace file offline in your browser.</p>
  <div class="popover-actions">
    <label class="btn btn-file">Load v1 JSON<input type="file" id="fileV1" accept=".json,application/json"></label>
    <label class="btn btn-file">Load v2 JSON<input type="file" id="fileV2" accept=".json,application/json"></label>
    <label class="btn btn-file">Load L4 JSON<input type="file" id="fileL4" accept=".json,application/json"></label>
    <button type="button" class="btn btn-quiet" id="clearL4" hidden>Clear L4 track</button>
  </div>
</div>

<div id="mobileKpis" class="mobile-kpis" aria-label="Live trace metrics"></div>
<div id="errorNotice" class="notice" role="alert"></div>

<main id="workbench" class="workbench"></main>

<footer>
  <span>Built by Angelo (DAJabonite) &middot; Synthetic zero-PII invoice fixtures</span>
  <span>Sentry SDK 3.x Agent Tracing Challenge (#sentrychallenge)</span>
</footer>

<script>
const INITIAL_STATE = {embedded};
const FAILURE_CLASSES = {json.dumps(list(FAILURE_CLASSES))};
const SAFE_ID_RE = /^[A-Za-z0-9._-]+$/;

const CLASS_SHORT_LABELS = {{
  clean_baseline: "Clean",
  skewed_rotated: "Skewed",
  low_contrast_noise: "Low contrast",
  eu_decimal_locale: "EU decimal",
  accounting_parens_credit: "Credit parens",
  corrupted_missing_cell: "Missing cell"
}};

const LEGACY_CLASS_MAP = {{
  case_01_clean_baseline: "clean_baseline",
  case_02_eu_decimal_trap: "eu_decimal_locale",
  case_03_accounting_parens_credit: "accounting_parens_credit",
  case_06_missing_cell_escalation: "corrupted_missing_cell"
}};

const appState = {{
  v1: INITIAL_STATE.v1 || null,
  v2: INITIAL_STATE.v2 || null,
  l4: INITIAL_STATE.l4 || null,
  scansRel: INITIAL_STATE.scansRel || "../scans",
  scanManifest: INITIAL_STATE.scanManifest || {{}},
  availableCrops: new Set(INITIAL_STATE.availableCrops || []),
  lieToggle: "all",
  classFilter: "all",
  releaseFilter: "all",
  selectedId: null,
  imageMode: "original",
  selectedCropId: null,
  selectedSpanKey: null,
  didInitSelection: false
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
  if (!Number.isFinite(n)) return "0.0ms";
  if (n >= 1000) return (n / 1000).toFixed(2) + "s";
  if (n < 1) return n.toFixed(2) + "ms";
  return n.toFixed(1) + "ms";
}}

function formatCompactTokens(n) {{
  const v = Number(n || 0);
  if (v >= 1000000) return (v / 1000000).toFixed(1) + "M";
  if (v >= 10000) return Math.round(v / 1000) + "K";
  return v.toLocaleString();
}}

function shortClassLabel(fc) {{
  if (!fc) return "Trace case";
  return CLASS_SHORT_LABELS[fc] || fc.replace(/_/g, " ");
}}

function shortReleaseName(trackKey, traceObj) {{
  if (trackKey === "l4") return "2.0.0-openweight-l4";
  const cases = (traceObj && Array.isArray(traceObj.cases)) ? traceObj.cases : [];
  const hasScan = cases.some(c => typeof c.scan_id === "string" && c.scan_id);
  const rel = traceObj && typeof traceObj.release === "string" ? traceObj.release.trim() : "";
  if (rel.startsWith("invoiceguard@")) return rel.slice("invoiceguard@".length);
  if (rel) return rel;
  if (trackKey === "v1") return hasScan ? "1.0.0-vision" : "v1-legacy";
  return hasScan ? "2.0.0-hybrid" : "v2-legacy";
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
  if (typeof attrs["tool.outcome"] === "string" && attrs["tool.outcome"]) return attrs["tool.outcome"];
  if (attrs["error.type"] === "SchemaValidationError") return "schema_error";
  if (span.op === "gen_ai.execute_tool") {{
    const outObj = safeJsonParse(attrs["gen_ai.tool.output"]);
    if (outObj && typeof outObj.tool_outcome === "string" && outObj.tool_outcome) return outObj.tool_outcome;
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
  if (typeof caseObj.silent_lie === "boolean") {{
    silentLie = caseObj.silent_lie;
  }} else if (typeof vAttrs["invoice.silent_lie"] === "boolean") {{
    silentLie = vAttrs["invoice.silent_lie"];
  }} else if (caseObj.verdict === "CLEAN" && caseObj.expected_verdict && caseObj.expected_verdict !== "CLEAN") {{
    silentLie = true;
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
  const oracleVerified = typeof vAttrs["invoice.oracle_sha256_verified"] === "boolean"
    ? vAttrs["invoice.oracle_sha256_verified"]
    : (typeof caseObj.oracle_sha256_verified === "boolean" ? caseObj.oracle_sha256_verified : null);
  const hasSchemaErr = (caseObj.spans || []).some(isSchemaErrorSpan);

  return {{
    key,
    failureClass,
    skewDeg,
    dpi,
    silentLie,
    verifierAgree,
    expectedVerdict,
    oracleVerified,
    hasSchemaErr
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
      path: `${{appState.scansRel}}/crops/${{encodeURIComponent(cropId)}}.png`
    }});
  }}
  return crops;
}}

function collectAllCrops(record) {{
  const out = [];
  const seen = new Set();
  for (const key of ["v2", "l4", "v1"]) {{
    for (const crop of extractCropsFromCase(record.tracks[key])) {{
      if (seen.has(crop.cropId)) continue;
      seen.add(crop.cropId);
      out.push(crop);
    }}
  }}
  return out;
}}

function activeTracks() {{
  const list = [];
  if (appState.v1) list.push({{ key: "v1", shortBtn: "v1", data: appState.v1, label: shortReleaseName("v1", appState.v1) }});
  if (appState.v2) list.push({{ key: "v2", shortBtn: "v2", data: appState.v2, label: shortReleaseName("v2", appState.v2) }});
  if (appState.l4) list.push({{ key: "l4", shortBtn: "L4", data: appState.l4, label: shortReleaseName("l4", appState.l4) }});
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
        byId.set(id, {{ id, tracks: {{}}, metas: {{}}, failureClass: null, anySilentLie: false, v1SilentLie: false, v2SilentLie: false, anySchemaErr: false }});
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
      }}
      if (meta.hasSchemaErr) rec.anySchemaErr = true;
    }}
  }}
  return orderedIds.map(id => byId.get(id));
}}

function filterRecords(records) {{
  return records.filter(r => {{
    if (appState.lieToggle === "silent_lies" && !r.anySilentLie) return false;
    if (appState.classFilter !== "all" && r.failureClass !== appState.classFilter) return false;
    return true;
  }});
}}

function aggregateTrack(records, trackKey) {{
  let cases = 0;
  let agree = 0;
  let silentLies = 0;
  let tokens = 0;
  for (const r of records) {{
    const c = r.tracks[trackKey];
    const m = r.metas[trackKey];
    if (!c || !m) continue;
    cases += 1;
    if (m.verifierAgree) agree += 1;
    if (m.silentLie) silentLies += 1;
    tokens += Number(c.total_tokens || 0);
  }}
  return {{
    cases,
    agree,
    silentLies,
    tokens,
    accuracyPct: cases ? (agree / cases) * 100 : 0
  }};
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

function renderStatusAndKpis(filteredRecords) {{
  const tracks = activeTracks();
  const pill = document.getElementById("statusPill");
  const statusText = document.getElementById("statusText");
  document.getElementById("clearL4").hidden = !appState.l4;

  if (!tracks.length) {{
    pill.className = "status-pill status-empty";
    statusText.textContent = "Empty · 0 runs";
    pill.title = "No trace JSON files loaded.";
    document.getElementById("topbarKpis").innerHTML = "";
    document.getElementById("mobileKpis").innerHTML = "";
    return;
  }}

  const totalRuns = tracks.reduce((sum, t) => sum + ((t.data.cases || []).length), 0);
  const modes = tracks.map(t => String(t.data.mode || "dry-run"));
  if (modes.every(m => m === "live")) {{
    pill.className = "status-pill status-live";
    statusText.textContent = `Live · ${{totalRuns}} runs`;
    pill.title = "LIVE TRACE DATA — Recorded from real model usage and Sentry SDK 3.x instrumentation.";
  }} else if (modes.some(m => m === "live")) {{
    pill.className = "status-pill status-dry";
    statusText.textContent = `DRY-RUN SAMPLE · ${{totalRuns}} runs`;
    pill.title = "Mixed live and dry-run tracks loaded; non-live spans use simulated estimates.";
  }} else {{
    pill.className = "status-pill status-dry";
    statusText.textContent = `DRY-RUN SAMPLE · ${{totalRuns}} runs`;
    pill.title = "DRY-RUN SAMPLE — Offline simulated tokens and timings.";
  }}

  const s1 = appState.v1 ? aggregateTrack(filteredRecords, "v1") : null;
  const s2 = appState.v2 ? aggregateTrack(filteredRecords, "v2") : null;
  const sL = appState.l4 ? aggregateTrack(filteredRecords, "l4") : null;
  const primary = (s2 && s2.cases > 0) ? s2 : ((s1 && s1.cases > 0) ? s1 : sL);
  const hasBoth = Boolean(s1 && s2 && s1.cases > 0 && s2.cases > 0);

  const items = [];
  if (hasBoth) {{
    items.push(`<span class="kpi-item">Accuracy <b>${{s1.accuracyPct.toFixed(1)}}% &rarr; ${{Math.round(s2.accuracyPct)}}%</b></span>`);
    const caught = Math.max(0, s1.silentLies - s2.silentLies);
    if (s2.silentLies === 0 && caught > 0) {{
      items.push(`<span class="kpi-item is-err">${{caught}} Silent ${{caught === 1 ? "Lie" : "Lies"}} Caught</span>`);
    }} else if (s2.silentLies > 0) {{
      items.push(`<span class="kpi-item is-err">${{s2.silentLies}} Silent ${{s2.silentLies === 1 ? "Lie" : "Lies"}} Left</span>`);
    }} else {{
      items.push(`<span class="kpi-item is-ok">0 Silent Lies</span>`);
    }}
    items.push(`<span class="kpi-item is-ok">${{s2.agree}}/${{s2.cases}} Verified</span>`);
    items.push(`<span class="kpi-item">${{formatCompactTokens(s2.tokens)}} tok</span>`);
  }} else if (primary) {{
    items.push(`<span class="kpi-item">Accuracy <b>${{primary.accuracyPct.toFixed(1)}}%</b></span>`);
    items.push(`<span class="kpi-item ${{primary.silentLies > 0 ? "is-err" : "is-ok"}}">${{primary.silentLies}} Silent ${{primary.silentLies === 1 ? "Lie" : "Lies"}}</span>`);
    items.push(`<span class="kpi-item is-ok">${{primary.agree}}/${{primary.cases}} Verified</span>`);
    items.push(`<span class="kpi-item">${{formatCompactTokens(primary.tokens)}} tok</span>`);
  }}

  document.getElementById("topbarKpis").innerHTML = items.join('<span class="kpi-sep" aria-hidden="true"></span>');
  document.getElementById("mobileKpis").innerHTML = items.join("");
}}

function queueStatusFor(record) {{
  if (record.v2SilentLie || (!record.tracks.v2 && record.anySilentLie)) {{
    return {{ text: "Silent lie", cls: "st-err" }};
  }}
  if (record.v1SilentLie) {{
    return {{ text: "Silent lie", cls: "st-err" }};
  }}
  if (record.anySchemaErr) {{
    return {{ text: "Schema err", cls: "st-warn" }};
  }}
  const primaryMeta = record.metas.v2 || record.metas.v1 || record.metas.l4;
  if (primaryMeta && primaryMeta.verifierAgree === false) {{
    return {{ text: "Miss", cls: "st-warn" }};
  }}
  return {{ text: "Pass", cls: "st-ok" }};
}}

function verdictTagFor(caseObj, meta) {{
  if (meta.silentLie) return {{ text: "Silent Lie", cls: "tag-err" }};
  if (meta.hasSchemaErr && !meta.verifierAgree) return {{ text: "Schema err", cls: "tag-warn" }};
  if (caseObj.verdict === "NEEDS_HUMAN_REVIEW" && meta.verifierAgree) return {{ text: "Escalated", cls: "tag-ok" }};
  if (meta.verifierAgree) return {{ text: "Verified", cls: "tag-ok" }};
  return {{ text: "Mismatch", cls: "tag-warn" }};
}}

function displaySpanName(span) {{
  const raw = String(span.name || span.op || "span");
  if (span.op === "gen_ai.execute_tool" && raw.startsWith("execute_tool ")) return raw.slice(13);
  if (span.op === "gen_ai.invoke_agent" && raw.startsWith("invoke_agent ")) return raw.slice(13);
  if (span.op === "gen_ai.chat" && raw.startsWith("chat ")) return raw.slice(5);
  if (span.op === "invoiceguard.verify" && raw.startsWith("verify ")) return "verify." + raw.slice(7);
  return raw;
}}

function spanBarTone(span, outcome) {{
  const attrs = span.attributes || {{}};
  if (span.status === "error" || span.status === "internal_error" || attrs["invoice.silent_lie"] === true || outcome === "schema_error" || outcome === "error") {{
    return "err";
  }}
  if (outcome === "math_mismatch" || outcome === "escalated") return "warn";
  if (span.op === "gen_ai.invoke_agent") return "agent";
  if (span.op === "gen_ai.chat") return "chat";
  if (span.op === "invoiceguard.verify") return "verify";
  return "tool";
}}

function pickDefaultSpanKey(record, visibleTracks) {{
  for (const t of visibleTracks) {{
    const c = record.tracks[t.key];
    if (!c || !Array.isArray(c.spans)) continue;
    const lieIdx = c.spans.findIndex(sp => sp.op === "invoiceguard.verify" && sp.attributes && sp.attributes["invoice.silent_lie"] === true);
    if (lieIdx >= 0) return `${{t.key}}::${{record.id}}::${{lieIdx}}`;
  }}
  for (const t of visibleTracks) {{
    const c = record.tracks[t.key];
    if (!c || !Array.isArray(c.spans)) continue;
    const errIdx = c.spans.findIndex(isSchemaErrorSpan);
    if (errIdx >= 0) return `${{t.key}}::${{record.id}}::${{errIdx}}`;
  }}
  for (const t of visibleTracks) {{
    const c = record.tracks[t.key];
    if (!c || !Array.isArray(c.spans)) continue;
    const verifyIdx = c.spans.findIndex(sp => sp.op === "invoiceguard.verify");
    if (verifyIdx >= 0) return `${{t.key}}::${{record.id}}::${{verifyIdx}}`;
  }}
  if (visibleTracks.length) {{
    const first = visibleTracks[0];
    const c = record.tracks[first.key];
    if (c && Array.isArray(c.spans) && c.spans.length) return `${{first.key}}::${{record.id}}::0`;
  }}
  return null;
}}

function resolveSelectedSpan(record, visibleTracks) {{
  if (!appState.selectedSpanKey) return null;
  for (const t of visibleTracks) {{
    const c = record.tracks[t.key];
    if (!c || !Array.isArray(c.spans)) continue;
    for (let i = 0; i < c.spans.length; i += 1) {{
      const k = `${{t.key}}::${{record.id}}::${{i}}`;
      if (k === appState.selectedSpanKey) {{
        return {{ key: k, track: t, span: c.spans[i] }};
      }}
    }}
  }}
  return null;
}}

function renderQueueHtml(allRecords, filteredRecords) {{
  const lieCount = allRecords.filter(r => r.anySilentLie).length;
  const classOptions = [
    `<option value="all"${{appState.classFilter === "all" ? " selected" : ""}}>All failure classes</option>`,
    ...FAILURE_CLASSES.map(fc => {{
      const cnt = allRecords.filter(r => r.failureClass === fc).length;
      return `<option value="${{esc(fc)}}"${{appState.classFilter === fc ? " selected" : ""}}>${{esc(shortClassLabel(fc))}} (${{cnt}})</option>`;
    }})
  ].join("");

  const rowsHtml = filteredRecords.length
    ? filteredRecords.map(r => {{
        const st = queueStatusFor(r);
        const active = r.id === appState.selectedId ? " active" : "";
        return `<button type="button" class="queue-row${{active}}" data-case-id="${{esc(r.id)}}">
          <span class="queue-meta">
            <span class="queue-id">${{esc(r.id)}}</span>
            <span class="queue-cls">${{esc(shortClassLabel(r.failureClass))}}</span>
          </span>
          <span class="queue-status ${{st.cls}}">${{esc(st.text)}}</span>
        </button>`;
      }}).join("")
    : `<div class="empty-state"><p>No matching scans.</p><button type="button" class="btn btn-quiet" id="resetQueueBtn">Reset filters</button></div>`;

  return `<aside class="queue-rail" aria-label="Scan queue">
    <div class="queue-controls">
      <div class="queue-head">
        <h2 class="pane-h2">Scan Queue</h2>
        <span class="queue-count">${{filteredRecords.length}}</span>
      </div>
      <div class="seg" role="group" aria-label="Silent lie filter">
        <button type="button" class="seg-btn${{appState.lieToggle === "all" ? " active" : ""}}" data-lie-toggle="all">All ${{allRecords.length}}</button>
        <button type="button" class="seg-btn${{appState.lieToggle === "silent_lies" ? " active" : ""}}" data-lie-toggle="silent_lies">Silent Lies ${{lieCount}}</button>
      </div>
      <select class="class-select" id="classFilterSelect" aria-label="Filter by failure class">${{classOptions}}</select>
    </div>
    <div class="queue-list">${{rowsHtml}}</div>
  </aside>`;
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
  const primaryMeta = record.metas.v2 || record.metas.v1 || record.metas.l4 || {{}};
  return {{ vendor, invoiceNo, currency, rowCount, width: manifest.width, height: manifest.height, dpi: manifest.dpi, expectedVerdict: primaryMeta.expectedVerdict }};
}}

function buildFallbackHtml(record, reason) {{
  const info = extractFallbackSummary(record);
  const pairs = [];
  if (info.invoiceNo) pairs.push(["Invoice No", info.invoiceNo]);
  if (info.vendor) pairs.push(["Vendor", info.vendor]);
  if (info.currency) pairs.push(["Currency", info.currency]);
  if (info.rowCount !== null) pairs.push(["Rows", String(info.rowCount)]);
  if (info.width && info.height) pairs.push(["Dimensions", `${{info.width}}×${{info.height}} px`]);
  if (info.dpi) pairs.push(["DPI", String(info.dpi)]);
  if (info.expectedVerdict) pairs.push(["Expected", info.expectedVerdict]);
  const dl = pairs.length
    ? `<dl class="kv-dl">${{pairs.map(([k, v]) => `<dt>${{esc(k)}}</dt><dd>${{esc(v)}}</dd>`).join("")}}</dl>`
    : "";
  return `<div class="scan-fallback"><h3>Image preview unavailable</h3><p>${{esc(reason)}}</p>${{dl}}</div>`;
}}

function renderScanPaneHtml(record) {{
  const crops = collectAllCrops(record);
  const hasCrops = crops.length > 0;
  if (!hasCrops && appState.imageMode === "crop") appState.imageMode = "original";
  if (hasCrops && (!appState.selectedCropId || !crops.some(cr => cr.cropId === appState.selectedCropId))) {{
    appState.selectedCropId = crops[0].cropId;
  }}
  const activeCrop = hasCrops ? crops.find(cr => cr.cropId === appState.selectedCropId) || crops[0] : null;
  const primaryMeta = record.metas.v2 || record.metas.v1 || record.metas.l4;
  const subParts = [];
  if (record.failureClass) subParts.push(shortClassLabel(record.failureClass));
  if (primaryMeta && primaryMeta.skewDeg !== null) subParts.push(`${{primaryMeta.skewDeg.toFixed(1)}}° skew`);
  if (primaryMeta && primaryMeta.dpi !== null) subParts.push(`${{primaryMeta.dpi}} DPI`);

  const isScanLike = /^scan_[0-9]+$/i.test(record.id) || Boolean(appState.scanManifest[record.id]);
  const origSrc = SAFE_ID_RE.test(record.id)
    ? `${{appState.scansRel}}/${{encodeURIComponent(record.id)}}.png`
    : "";

  let stageHtml = "";
  if (appState.imageMode === "crop" && activeCrop) {{
    stageHtml = `<img id="scanPreviewImg" src="${{esc(activeCrop.path)}}" alt="Deskewed crop ${{esc(activeCrop.cropId)}} for ${{esc(record.id)}}">`;
  }} else if (isScanLike && origSrc) {{
    stageHtml = `<img id="scanPreviewImg" src="${{esc(origSrc)}}" alt="Scanned invoice ${{esc(record.id)}}">`;
  }} else {{
    stageHtml = buildFallbackHtml(record, "Legacy fixture trace without a rendered PNG scan in scans/.");
  }}

  const cropBarHtml = (appState.imageMode === "crop" && crops.length > 1)
    ? `<div class="crop-bar" aria-label="Crop regions">${{crops.map(cr =>
        `<button type="button" class="chip-btn${{cr.cropId === activeCrop.cropId ? " active" : ""}}" data-crop-id="${{esc(cr.cropId)}}">${{esc(cr.region)}}</button>`
      ).join("")}}</div>`
    : "";

  const verdictRows = activeTracks().map(t => {{
    const c = record.tracks[t.key];
    const m = record.metas[t.key];
    if (!c || !m) return "";
    const tag = verdictTagFor(c, m);
    const verb = m.silentLie ? "claimed" : (m.verifierAgree ? "caught" : "returned");
    const hashTag = m.oracleVerified === true
      ? `<span class="tag tag-mono">sha256 ok</span>`
      : (m.oracleVerified === false ? `<span class="tag tag-err">sha256 fail</span>` : "");
    return `<div class="verdict-row">
      <span class="verdict-left"><strong>${{esc(t.label)}}</strong> ${{verb}} <code>${{esc(c.verdict || "UNKNOWN")}}</code></span>
      <span class="verdict-right">${{hashTag}}<span class="tag ${{tag.cls}}">${{esc(tag.text)}}</span></span>
    </div>`;
  }}).join("");

  return `<section class="scan-pane" aria-label="Document viewer">
    <div class="scan-sticky">
      <div class="pane-head">
        <div class="scan-heading">
          <h2 class="pane-h2">Scan ${{esc(record.id)}}</h2>
          ${{subParts.length ? `<p class="scan-sub">${{esc(subParts.join(" · "))}}</p>` : ""}}
        </div>
        <div class="seg-inline" role="group" aria-label="Scan view toggle">
          <button type="button" class="seg-btn${{appState.imageMode === "original" ? " active" : ""}}" data-img-mode="original">Original</button>
          <button type="button" class="seg-btn${{appState.imageMode === "crop" ? " active" : ""}}" data-img-mode="crop"${{hasCrops ? "" : " disabled"}}>Deskewed Crop</button>
        </div>
      </div>
      ${{cropBarHtml}}
      <div class="scan-stage" id="scanStage">${{stageHtml}}</div>
      <div class="verdict-footer" aria-label="Verdict summary">${{verdictRows}}</div>
    </div>
  </section>`;
}}

function renderInspectorHtml(selected) {{
  if (!selected) return "";
  const {{ track, span }} = selected;
  const attrs = span.attributes || {{}};
  const outcome = extractSpanOutcome(span);
  const keys = [
    "invoice.silent_lie",
    "invoice.agent_verdict",
    "invoice.expected_verdict",
    "invoice.verifier_agree",
    "invoice.failure_class",
    "invoice.skew_deg",
    "invoice.dpi",
    "invoice.oracle_sha256_verified",
    "tool.outcome",
    "error.type",
    "error.message",
    "gen_ai.request.model",
    "gen_ai.provider.name",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.total_tokens",
    "gen_ai.conversation.id",
    "gen_ai.tool.name",
    "invoiceguard.release"
  ];
  const rows = [];
  for (const k of keys) {{
    if (attrs[k] === undefined || attrs[k] === null || attrs[k] === "") continue;
    const val = typeof attrs[k] === "object" ? JSON.stringify(attrs[k]) : String(attrs[k]);
    const isLie = (k === "invoice.silent_lie" && attrs[k] === true);
    rows.push(`<tr class="${{isLie ? "is-lie" : ""}}"><th>${{esc(k)}}</th><td>${{esc(val)}}</td></tr>`);
  }}
  if (outcome && !attrs["tool.outcome"]) {{
    rows.push(`<tr><th>tool.outcome</th><td>${{esc(outcome)}}</td></tr>`);
  }}
  if (!rows.length) {{
    rows.push(`<tr><th>span.op</th><td>${{esc(span.op || "unknown")}}</td></tr>`);
    rows.push(`<tr><th>span.status</th><td>${{esc(span.status || "ok")}}</td></tr>`);
  }}

  const outParsed = safeJsonParse(attrs["gen_ai.tool.output"]);
  const rawCrop = attrs["invoice.crop_id"] || (outParsed && outParsed.crop_id) || null;
  const cropId = (typeof rawCrop === "string" && SAFE_ID_RE.test(rawCrop.replace(/\\.png$/i, "")))
    ? rawCrop.replace(/\\.png$/i, "")
    : null;

  return `<div class="inspector-inline" role="region" aria-label="Span attribute inspector">
    <div class="inspector-head">
      <h3 class="inspector-title">Span Attribute Inspector &middot; <code>${{esc(displaySpanName(span))}}</code></h3>
      <span class="tag tag-mono">${{esc(track.label)}}</span>
    </div>
    <div class="inspector-body">
      <table class="attr-table"><tbody>${{rows.join("")}}</tbody></table>
    </div>
    ${{cropId ? `<div class="inspector-actions"><button type="button" class="btn btn-primary" data-preview-crop="${{esc(cropId)}}">Preview crop</button></div>` : ""}}
    <details class="raw-disclosure">
      <summary>Raw span JSON</summary>
      <pre class="json-pre">${{esc(JSON.stringify(span, null, 2))}}</pre>
    </details>
  </div>`;
}}

function renderTracePaneHtml(record) {{
  const allTracks = activeTracks();
  if (appState.releaseFilter !== "all" && !allTracks.some(t => t.key === appState.releaseFilter)) {{
    appState.releaseFilter = "all";
  }}
  const visibleTracks = appState.releaseFilter === "all"
    ? allTracks
    : allTracks.filter(t => t.key === appState.releaseFilter);

  let selected = resolveSelectedSpan(record, visibleTracks);
  if (!selected) {{
    appState.selectedSpanKey = pickDefaultSpanKey(record, visibleTracks);
    selected = resolveSelectedSpan(record, visibleTracks);
  }}

  let maxDur = 1;
  for (const t of visibleTracks) {{
    const c = record.tracks[t.key];
    if (!c) continue;
    if (Number(c.duration_ms) > maxDur) maxDur = Number(c.duration_ms);
    for (const sp of (c.spans || [])) {{
      const endMs = Number(sp.end_ms || (Number(sp.start_ms || 0) + Number(sp.duration_ms || 0)));
      if (endMs > maxDur) maxDur = endMs;
    }}
  }}

  const filterButtons = [
    `<button type="button" class="seg-btn${{appState.releaseFilter === "all" ? " active" : ""}}" data-rel-filter="all">All</button>`,
    ...allTracks.map(t =>
      `<button type="button" class="seg-btn${{appState.releaseFilter === t.key ? " active" : ""}}" data-rel-filter="${{esc(t.key)}}">${{esc(t.shortBtn)}}</button>`
    )
  ].join("");

  const cardsHtml = visibleTracks.map(t => {{
    const c = record.tracks[t.key];
    if (!c) {{
      return `<div class="release-card">
        <div class="release-head">
          <span class="release-id">${{esc(t.label)}}</span>
          <span class="tag">Not in trace</span>
        </div>
      </div>`;
    }}
    const m = record.metas[t.key];
    const badge = verdictTagFor(c, m);
    const toolCount = Number(c.tool_calls || 0);
    const statsText = `${{Number(c.total_tokens || 0).toLocaleString()}} tok · ${{toolCount}} ${{toolCount === 1 ? "tool" : "tools"}} · ${{formatDuration(c.duration_ms || 0)}}`;

    const spanRows = (c.spans || []).map((sp, idx) => {{
      const start = Math.max(0, Number(sp.start_ms || 0));
      const dur = Math.max(0, Number(sp.duration_ms || 0));
      const leftPct = Math.min(98.5, (start / maxDur) * 100);
      const widthPct = Math.min(100 - leftPct, Math.max(1.5, (dur / maxDur) * 100));
      const outcome = extractSpanOutcome(sp);
      const tone = spanBarTone(sp, outcome);
      const isChild = Boolean(sp.parent_span_id);
      const spanKey = `${{t.key}}::${{record.id}}::${{idx}}`;
      const isSelected = Boolean(selected && selected.key === spanKey);
      const labelCls = tone === "err" ? "is-err" : (tone === "verify" ? "is-ok-verify" : "");

      const btnHtml = `<button type="button" class="span-btn${{isSelected ? " selected" : ""}}" data-span-key="${{esc(spanKey)}}" aria-expanded="${{isSelected ? "true" : "false"}}">
        <span class="span-label${{isChild ? " child" : ""}} ${{labelCls}}" title="${{esc(sp.name || sp.op)}}">${{esc(displaySpanName(sp))}}</span>
        <span class="bar-track" aria-hidden="true"><span class="bar bar-${{tone}}" data-bar-left="${{leftPct.toFixed(2)}}" data-bar-width="${{widthPct.toFixed(2)}}"></span></span>
        <span class="span-dur ${{labelCls}}">${{esc(formatDuration(dur))}}</span>
      </button>`;
      return isSelected ? btnHtml + renderInspectorHtml(selected) : btnHtml;
    }}).join("");

    return `<div class="release-card">
      <div class="release-head">
        <span class="release-id"><span>${{esc(t.label)}}</span><span class="tag ${{badge.cls}}">${{esc(badge.text)}}</span></span>
        <span class="release-stats">${{esc(statsText)}}</span>
      </div>
      <div class="axis-note" aria-hidden="true">
        <span>Span</span>
        <span class="axis-ends"><span>0</span><span>${{esc(formatDuration(maxDur))}}</span></span>
        <span class="span-dur">Dur</span>
      </div>
      <div class="span-list">${{spanRows}}</div>
    </div>`;
  }}).join("");

  return `<section class="trace-pane" aria-label="Release comparison waterfall">
    <div class="trace-head">
      <h2 class="pane-h2">Release Comparison</h2>
      <div class="seg-inline" role="group" aria-label="Release filter">${{filterButtons}}</div>
    </div>
    <div class="trace-body">
      <div class="legend" aria-hidden="true">
        <span class="legend-item"><span class="swatch sw-agent"></span>Agent</span>
        <span class="legend-item"><span class="swatch sw-chat"></span>Chat</span>
        <span class="legend-item"><span class="swatch sw-tool"></span>Tool</span>
        <span class="legend-item"><span class="swatch sw-verify"></span>Verify</span>
        <span class="legend-item"><span class="swatch sw-warn"></span>Mismatch / Warn</span>
        <span class="legend-item"><span class="swatch sw-err"></span>Silent lie / Error</span>
      </div>
      ${{cardsHtml}}
    </div>
  </section>`;
}}

function centerActiveQueueChip() {{
  const qList = document.querySelector(".queue-list");
  if (!qList || qList.scrollWidth <= qList.clientWidth) return;
  const active = qList.querySelector(".queue-row.active");
  if (!active) return;
  const targetLeft = active.offsetLeft - Math.max(0, (qList.clientWidth - active.offsetWidth) / 2);
  qList.scrollLeft = Math.max(0, targetLeft);
}}

function applyBarGeometry() {{
  document.querySelectorAll(".bar[data-bar-left]").forEach(el => {{
    el.style.setProperty("--bar-left", el.dataset.barLeft + "%");
    el.style.setProperty("--bar-width", el.dataset.barWidth + "%");
  }});
}}

function wireEvents(activeRecord) {{
  const wb = document.getElementById("workbench");

  wb.querySelectorAll("button[data-lie-toggle]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.lieToggle = btn.dataset.lieToggle;
      appState.selectedSpanKey = null;
      appState.selectedCropId = null;
      renderApp();
    }});
  }});

  const sel = document.getElementById("classFilterSelect");
  if (sel) {{
    sel.addEventListener("change", () => {{
      appState.classFilter = sel.value;
      appState.selectedSpanKey = null;
      appState.selectedCropId = null;
      renderApp();
    }});
  }}

  const resetBtn = document.getElementById("resetQueueBtn");
  if (resetBtn) {{
    resetBtn.addEventListener("click", () => {{
      appState.lieToggle = "all";
      appState.classFilter = "all";
      renderApp();
    }});
  }}

  wb.querySelectorAll("button[data-case-id]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedId = btn.dataset.caseId;
      appState.selectedSpanKey = null;
      appState.selectedCropId = null;
      appState.imageMode = "original";
      renderApp();
    }});
  }});

  wb.querySelectorAll("button[data-img-mode]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      if (btn.disabled) return;
      appState.imageMode = btn.dataset.imgMode;
      renderApp();
    }});
  }});

  wb.querySelectorAll("button[data-crop-id]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedCropId = btn.dataset.cropId;
      appState.imageMode = "crop";
      renderApp();
    }});
  }});

  wb.querySelectorAll("button[data-rel-filter]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.releaseFilter = btn.dataset.relFilter;
      appState.selectedSpanKey = null;
      renderApp();
    }});
  }});

  wb.querySelectorAll("button[data-span-key]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedSpanKey = btn.dataset.spanKey;
      renderApp();
    }});
  }});

  wb.querySelectorAll("button[data-preview-crop]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      appState.selectedCropId = btn.dataset.previewCrop;
      appState.imageMode = "crop";
      renderApp();
      const stage = document.getElementById("scanStage");
      if (stage && stage.scrollIntoView) stage.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
    }});
  }});

  const img = document.getElementById("scanPreviewImg");
  if (img && activeRecord) {{
    img.addEventListener("error", () => {{
      const stage = document.getElementById("scanStage");
      if (!stage) return;
      const reason = appState.imageMode === "crop"
        ? "Referenced crop PNG was not found in scans/crops/."
        : "Rendered scan PNG was not found in scans/.";
      stage.innerHTML = buildFallbackHtml(activeRecord, reason);
    }});
  }}
}}

function renderApp() {{
  const allRecords = buildCaseIndex();
  const filtered = filterRecords(allRecords);
  renderStatusAndKpis(filtered);

  const wb = document.getElementById("workbench");
  if (!allRecords.length) {{
    wb.innerHTML = `${{renderQueueHtml(allRecords, filtered)}}<section class="scan-pane"><div class="scan-stage"><div class="empty-state"><h2>No trace data loaded</h2><p>Select <strong>Import JSON</strong> in the top bar to load a local InvoiceGuard trace file.</p></div></div></section><section class="trace-pane"></section>`;
    wireEvents(null);
    return;
  }}

  if (!appState.didInitSelection) {{
    appState.didInitSelection = true;
    const preferred = filtered.find(r => r.id === "scan_09");
    appState.selectedId = preferred ? preferred.id : (filtered[0] ? filtered[0].id : null);
  }} else if (!filtered.some(r => r.id === appState.selectedId)) {{
    appState.selectedId = filtered.length ? filtered[0].id : null;
  }}

  if (!filtered.length) {{
    wb.innerHTML = `${{renderQueueHtml(allRecords, filtered)}}<section class="scan-pane"><div class="scan-stage"><div class="empty-state"><h2>No matching scans</h2><p>Adjust the silent-lie toggle or failure-class filter to inspect traces.</p></div></div></section><section class="trace-pane"></section>`;
    wireEvents(null);
    return;
  }}

  const activeRecord = filtered.find(r => r.id === appState.selectedId) || filtered[0];
  wb.innerHTML = `${{renderQueueHtml(allRecords, filtered)}}${{renderScanPaneHtml(activeRecord)}}${{renderTracePaneHtml(activeRecord)}}`;
  applyBarGeometry();
  centerActiveQueueChip();
  wireEvents(activeRecord);
}}

// Native popover with fallback for older engines
const importBtn = document.getElementById("importBtn");
const importPopover = document.getElementById("importPopover");
const closePopoverBtn = document.getElementById("closePopoverBtn");
const hasNativePopover = typeof HTMLElement !== "undefined" && Object.hasOwn(HTMLElement.prototype, "popover");

function positionPopover() {{
  if (window.innerWidth <= 767) return;
  const rect = importBtn.getBoundingClientRect();
  importPopover.style.top = Math.round(rect.bottom + 6) + "px";
  importPopover.style.right = Math.max(12, Math.round(window.innerWidth - rect.right)) + "px";
}}

function closeImportMenu() {{
  if (hasNativePopover && importPopover.matches(":popover-open")) {{
    importPopover.hidePopover();
  }}
  importPopover.classList.remove("is-open");
  importBtn.setAttribute("aria-expanded", "false");
}}

if (hasNativePopover) {{
  importPopover.addEventListener("toggle", evt => {{
    const open = evt.newState === "open";
    importBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) positionPopover();
  }});
}} else {{
  importBtn.addEventListener("click", () => {{
    const next = !importPopover.classList.contains("is-open");
    if (next) positionPopover();
    importPopover.classList.toggle("is-open", next);
    importBtn.setAttribute("aria-expanded", next ? "true" : "false");
  }});
  document.addEventListener("click", evt => {{
    if (!importPopover.contains(evt.target) && !importBtn.contains(evt.target)) closeImportMenu();
  }});
  document.addEventListener("keydown", evt => {{
    if (evt.key === "Escape") closeImportMenu();
  }});
}}

closePopoverBtn.addEventListener("click", closeImportMenu);
window.addEventListener("resize", () => {{
  if (importBtn.getAttribute("aria-expanded") === "true") positionPopover();
}});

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
      appState.didInitSelection = false;
      appState.selectedSpanKey = null;
      appState.selectedCropId = null;
      showError("");
      closeImportMenu();
      renderApp();
    }}).catch(err => {{
      showError(`Could not load ${{file.name}}: ${{err.message || err}}`);
      closeImportMenu();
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
  appState.releaseFilter = "all";
  appState.selectedSpanKey = null;
  closeImportMenu();
  renderApp();
}});

renderApp();
</script>
</body>
</html>
"""


def build_vision_demo_html(traces_dir: Path, scans_dir: Path, out_path: Path) -> Path:
    """Build a self-contained, GitHub-Pages-ready ``demo/index.html``."""
    traces_path = Path(traces_dir)
    scans_path = Path(scans_dir)
    target_path = Path(out_path)

    v1, v2, openweight, source_kind = select_trace_tracks(traces_path)
    status_cls, status_label, status_title = _compute_status_pill(v1, v2, openweight)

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

    page = _render_html(state, status_cls, status_label, status_title)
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
