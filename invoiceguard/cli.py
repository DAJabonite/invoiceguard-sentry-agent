"""CLI entrypoint for InvoiceGuard benchmark, trace comparison, and HTML demo builder."""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
from pathlib import Path
from typing import Any

from .agent import DEFAULT_MODEL, run_benchmark, run_vision_benchmark
from .fixtures import list_cases

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def _pct_delta(before: float, after: float) -> str:
    if before == 0:
        return "n/a" if after == 0 else "+100.0%"
    delta = ((after - before) / before) * 100.0
    return f"{delta:+.1f}%"


def format_comparison_markdown(v1_data: dict[str, Any], v2_data: dict[str, Any]) -> str:
    """Format a Markdown Before/After comparison table from v1 and v2 trace JSON."""
    s1 = v1_data["summary"]
    s2 = v2_data["summary"]
    mode1 = v1_data.get("mode", "unknown")
    mode2 = v2_data.get("mode", "unknown")
    is_dry = "dry-run" in {mode1, mode2}
    banner = (
        "> **NOTE (DRY-RUN):** Simulated offline tokens/timings from `MockLLMBackend`. "
        "Re-run without `--dry-run` with `GEMINI_API_KEY` + `SENTRY_DSN` for real Sentry/Gemini numbers.\n\n"
        if is_dry
        else ""
    )

    caught1 = f"{s1['caught_error_codes_total']}/{s1['expected_error_codes_total']}"
    caught2 = f"{s2['caught_error_codes_total']}/{s2['expected_error_codes_total']}"

    lines = [
        banner + f"### InvoiceGuard Comparison (`{v1_data.get('model')}` | mode: `{mode1}` vs `{mode2}`)",
        "",
        "| Metric | v1 (Buggy Baseline) | v2 (Trace-Driven Fix) | Delta |",
        "|---|---:|---:|---:|",
        f"| Total latency (ms) | {s1['total_duration_ms']:.2f} | {s2['total_duration_ms']:.2f} | {_pct_delta(s1['total_duration_ms'], s2['total_duration_ms'])} |",
        f"| Avg latency / case (ms) | {s1['avg_duration_ms']:.2f} | {s2['avg_duration_ms']:.2f} | {_pct_delta(s1['avg_duration_ms'], s2['avg_duration_ms'])} |",
        f"| Input tokens | {s1['input_tokens']:,} | {s2['input_tokens']:,} | {_pct_delta(s1['input_tokens'], s2['input_tokens'])} |",
        f"| Output tokens | {s1['output_tokens']:,} | {s2['output_tokens']:,} | {_pct_delta(s1['output_tokens'], s2['output_tokens'])} |",
        f"| Total tokens | {s1['total_tokens']:,} | {s2['total_tokens']:,} | {_pct_delta(s1['total_tokens'], s2['total_tokens'])} |",
        f"| Tool calls | {s1['tool_calls']} | {s2['tool_calls']} | {_pct_delta(s1['tool_calls'], s2['tool_calls'])} |",
        f"| Duplicate tool reads | {s1['duplicate_tool_calls']} | {s2['duplicate_tool_calls']} | {_pct_delta(s1['duplicate_tool_calls'], s2['duplicate_tool_calls'])} |",
        f"| Tool errors | {s1['tool_errors']} | {s2['tool_errors']} | {_pct_delta(s1['tool_errors'], s2['tool_errors'])} |",
        f"| Discrepancy codes caught | {caught1} | {caught2} | +{s2['caught_error_codes_total'] - s1['caught_error_codes_total']} |",
        f"| Case accuracy | {s1['accurate_cases']}/{s1['total_cases']} ({s1['accuracy_pct']:.1f}%) | {s2['accurate_cases']}/{s2['total_cases']} ({s2['accuracy_pct']:.1f}%) | {s2['accuracy_pct'] - s1['accuracy_pct']:+.1f} pp |",
        "",
        "#### Per-Case Verdicts",
        "",
        "| Case | Expected | v1 Verdict | v1 Tokens | v1 Dupes | v2 Verdict | v2 Tokens | v2 Dupes |",
        "|---|---|---|---:|---:|---|---:|---:|",
    ]
    v2_by_case = {c["case_id"]: c for c in v2_data.get("cases", [])}
    for c1 in v1_data.get("cases", []):
        cid = c1["case_id"]
        c2 = v2_by_case.get(cid, {})
        v1_mark = "PASS" if c1.get("accurate") else "MISS"
        v2_mark = "PASS" if c2.get("accurate") else "MISS"
        lines.append(
            f"| `{cid}` | `{c1['expected_verdict']}` | `{c1['verdict']}` ({v1_mark}) | "
            f"{c1['total_tokens']:,} | {c1['duplicate_tool_calls']} | "
            f"`{c2.get('verdict', 'n/a')}` ({v2_mark}) | "
            f"{c2.get('total_tokens', 0):,} | {c2.get('duplicate_tool_calls', 0)} |"
        )
    return "\n".join(lines) + "\n"


def _pick_latest_pair(traces_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Prefer live trace pairs; fall back cleanly to latest dry-run pair."""
    live_v1 = traces_dir / "latest_v1_live.json"
    live_v2 = traces_dir / "latest_v2_live.json"
    if live_v1.is_file() and live_v2.is_file():
        return (
            json.loads(live_v1.read_text(encoding="utf-8")),
            json.loads(live_v2.read_text(encoding="utf-8")),
        )

    dry_v1 = traces_dir / "latest_v1_dryrun.json"
    dry_v2 = traces_dir / "latest_v2_dryrun.json"
    if dry_v1.is_file() and dry_v2.is_file():
        return (
            json.loads(dry_v1.read_text(encoding="utf-8")),
            json.loads(dry_v2.read_text(encoding="utf-8")),
        )

    raise FileNotFoundError(
        f"No v1/v2 trace pair found in {traces_dir}. Run `python -m invoiceguard run --version both --dry-run` first."
    )


def build_demo_html(traces_dir: Path, out_path: Path) -> Path:
    """Generate a zero-dependency interactive HTML span waterfall comparison page."""
    v1_data, v2_data = _pick_latest_pair(traces_dir)
    mode = "live" if v1_data.get("mode") == "live" and v2_data.get("mode") == "live" else "dry-run"
    embedded = json.dumps({"v1": v1_data, "v2": v2_data}, ensure_ascii=False).replace("</", "<\\/")
    banner_class = "banner-live" if mode == "live" else "banner-dry"
    banner_text = (
        "LIVE TRACE DATA — Recorded from real Gemini API usage_metadata & Sentry SDK 3.x instrumentation."
        if mode == "live"
        else "DRY-RUN SAMPLE — Offline simulated tokens & timings from MockLLMBackend (NOT live Gemini/Sentry metrics). Load live JSON files below or rerun build-demo after a live run."
    )
    title_text = html.escape("InvoiceGuard — Sentry Agent Tracing Waterfall Viewer")

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_text}</title>
<style>
  :root {{
    --bg: #0f0d16;
    --panel: #191525;
    --panel-alt: #211c30;
    --border: #322a47;
    --text: #ece7f6;
    --muted: #a69cc2;
    --accent: #79628c;
    --sentry: #9f7aea;
    --ok: #34d399;
    --warn: #fbbf24;
    --err: #f87171;
    --agent: #6366f1;
    --chat: #38bdf8;
    --tool: #a78bfa;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  header {{
    padding: 20px 28px;
    border-bottom: 1px solid var(--border);
    background: linear-gradient(135deg, #161224 0%, #1e1633 100%);
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    justify-content: space-between;
    align-items: center;
  }}
  header h1 {{ margin: 0; font-size: 20px; letter-spacing: -0.02em; }}
  header p {{ margin: 4px 0 0; color: var(--muted); font-size: 13px; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
  .controls label {{
    font-size: 12px; color: var(--muted); background: var(--panel);
    border: 1px solid var(--border); padding: 6px 10px; border-radius: 6px; cursor: pointer;
  }}
  .controls input[type="file"] {{ display: none; }}
  .banner {{
    padding: 10px 28px; font-size: 13px; font-weight: 600;
    border-bottom: 1px solid var(--border);
  }}
  .banner-dry {{ background: rgba(251, 191, 36, 0.14); color: var(--warn); }}
  .banner-live {{ background: rgba(52, 211, 153, 0.14); color: var(--ok); }}
  main {{ max-width: 1380px; margin: 0 auto; padding: 22px 28px 40px; }}
  .kpis {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 12px; margin-bottom: 20px;
  }}
  .kpi {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
  }}
  .kpi .label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
  .kpi .val {{ font-size: 22px; font-weight: 700; margin-top: 6px; }}
  .kpi .sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; }}
  .tab {{
    background: var(--panel); color: var(--muted); border: 1px solid var(--border);
    padding: 8px 12px; border-radius: 8px; font-size: 12px; cursor: pointer;
  }}
  .tab.active {{ background: #2c2344; color: var(--text); border-color: var(--sentry); }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  @media (max-width: 980px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
  }}
  .card-head {{
    padding: 12px 16px; background: var(--panel-alt); border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
  }}
  .badge {{
    font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px;
    text-transform: uppercase; letter-spacing: 0.04em;
  }}
  .badge-pass {{ background: rgba(52, 211, 153, 0.16); color: var(--ok); }}
  .badge-miss {{ background: rgba(248, 113, 113, 0.16); color: var(--err); }}
  .card-meta {{ padding: 10px 16px; font-size: 12px; color: var(--muted); border-bottom: 1px solid var(--border); }}
  .waterfall {{ padding: 12px 16px; }}
  .span-row {{
    display: grid; grid-template-columns: 205px 1fr 68px; gap: 10px; align-items: center;
    padding: 6px 4px; border-radius: 6px; cursor: pointer; font-size: 12px;
  }}
  .span-row:hover {{ background: rgba(159, 122, 234, 0.10); }}
  .span-label {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .span-label.child {{ padding-left: 14px; color: var(--muted); }}
  .bar-track {{ position: relative; height: 18px; background: #120f1c; border-radius: 4px; overflow: hidden; }}
  .bar {{ position: absolute; top: 2px; height: 14px; border-radius: 3px; min-width: 4px; }}
  .bar.agent {{ background: var(--agent); }}
  .bar.chat {{ background: var(--chat); }}
  .bar.tool {{ background: var(--tool); }}
  .bar.err {{ background: var(--err); }}
  .dur {{ text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }}
  .inspector {{
    margin-top: 18px; background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 16px;
  }}
  .inspector h3 {{ margin: 0 0 8px; font-size: 14px; }}
  pre {{
    margin: 0; background: #120f1c; padding: 12px; border-radius: 8px;
    overflow-x: auto; font-size: 12px; color: #dcd4f0;
  }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; padding-top: 24px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>InvoiceGuard — Sentry SDK 3.x Agent Tracing Viewer</h1>
    <p>Zero-dependency side-by-side span waterfall comparator for v1 (buggy baseline) vs v2 (trace-driven fix).</p>
  </div>
  <div class="controls">
    <label>Load v1 JSON <input type="file" id="fileV1" accept=".json"></label>
    <label>Load v2 JSON <input type="file" id="fileV2" accept=".json"></label>
  </div>
</header>
<div id="modeBanner" class="banner {banner_class}">{html.escape(banner_text)}</div>
<main>
  <section id="kpis" class="kpis"></section>
  <div id="tabs" class="tabs"></div>
  <section class="grid">
    <div class="card" id="cardV1"></div>
    <div class="card" id="cardV2"></div>
  </section>
  <section class="inspector">
    <h3 id="inspectorTitle">Span Attribute Inspector (click any span bar above)</h3>
    <pre id="inspectorBody">Select a span to inspect gen_ai.* attributes, conversation ID, token usage, and status.</pre>
  </section>
  <footer>InvoiceGuard synthetic zero-PII fixtures &bull; Built for DEV.to Sentry Agent Tracing Challenge (#sentrychallenge)</footer>
</main>
<script>
const STATE = {embedded};
let selectedCase = null;

function esc(s) {{
  return String(s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
}}

function pctDelta(before, after) {{
  if (!before) return after ? "+100%" : "0%";
  const d = ((after - before) / before) * 100;
  return (d >= 0 ? "+" : "") + d.toFixed(1) + "%";
}}

function barClass(span) {{
  if (span.status === "error" || span.status === "internal_error") return "err";
  if (span.op === "gen_ai.invoke_agent") return "agent";
  if (span.op === "gen_ai.chat") return "chat";
  return "tool";
}}

function renderBanner() {{
  const live = STATE.v1.mode === "live" && STATE.v2.mode === "live";
  const el = document.getElementById("modeBanner");
  el.className = "banner " + (live ? "banner-live" : "banner-dry");
  el.textContent = live
    ? "LIVE TRACE DATA — Recorded from real Gemini API usage_metadata & Sentry SDK 3.x instrumentation."
    : "DRY-RUN SAMPLE — Offline simulated tokens & timings from MockLLMBackend (NOT live Gemini/Sentry metrics). Load live JSON files or rerun build-demo after a live run.";
}}

function renderKPIs() {{
  const s1 = STATE.v1.summary, s2 = STATE.v2.summary;
  const items = [
    ["Total Tokens", s2.total_tokens.toLocaleString(), `v1: ${{s1.total_tokens.toLocaleString()}} (${{pctDelta(s1.total_tokens, s2.total_tokens)}})`],
    ["Tool Calls", String(s2.tool_calls), `v1: ${{s1.tool_calls}} (${{pctDelta(s1.tool_calls, s2.tool_calls)}})`],
    ["Duplicate Reads", String(s2.duplicate_tool_calls), `v1: ${{s1.duplicate_tool_calls}} (${{pctDelta(s1.duplicate_tool_calls, s2.duplicate_tool_calls)}})`],
    ["Error Codes Caught", `${{s2.caught_error_codes_total}}/${{s2.expected_error_codes_total}}`, `v1: ${{s1.caught_error_codes_total}}/${{s1.expected_error_codes_total}}`],
    ["Case Accuracy", `${{s2.accuracy_pct.toFixed(1)}}%`, `v1: ${{s1.accuracy_pct.toFixed(1)}}% (${{s2.accurate_cases}}/${{s2.total_cases}} pass)`],
    ["Total Latency", `${{s2.total_duration_ms.toFixed(1)}} ms`, `v1: ${{s1.total_duration_ms.toFixed(1)}} ms (${{pctDelta(s1.total_duration_ms, s2.total_duration_ms)}})`]
  ];
  document.getElementById("kpis").innerHTML = items.map(([l, v, s]) =>
    `<div class="kpi"><div class="label">${{esc(l)}}</div><div class="val">${{esc(v)}}</div><div class="sub">${{esc(s)}}</div></div>`
  ).join("");
}}

function renderCard(elId, title, caseObj, maxDur) {{
  const el = document.getElementById(elId);
  if (!caseObj) {{
    el.innerHTML = `<div class="card-head"><strong>${{esc(title)}}</strong></div><div class="waterfall">Case missing in trace.</div>`;
    return;
  }}
  const badge = caseObj.accurate
    ? `<span class="badge badge-pass">PASS</span>`
    : `<span class="badge badge-miss">MISS</span>`;
  const rows = caseObj.spans.map((sp, i) => {{
    const left = maxDur > 0 ? Math.max(0, (sp.start_ms / maxDur) * 100) : 0;
    const width = maxDur > 0 ? Math.max(1.2, (sp.duration_ms / maxDur) * 100) : 2;
    const cls = sp.parent_span_id ? "span-label child" : "span-label";
    return `<div class="span-row" data-ver="${{esc(caseObj.version)}}" data-idx="${{i}}">
      <div class="${{cls}}" title="${{esc(sp.name)}}">${{esc(sp.name)}}</div>
      <div class="bar-track"><div class="bar ${{barClass(sp)}}" style="left:${{left.toFixed(2)}}%;width:${{Math.min(100 - left, width).toFixed(2)}}%"></div></div>
      <div class="dur">${{sp.duration_ms.toFixed(2)}} ms</div>
    </div>`;
  }}).join("");
  el.innerHTML = `
    <div class="card-head">
      <strong>${{esc(title)}} — <code>${{esc(caseObj.verdict)}}</code></strong>
      ${{badge}}
    </div>
    <div class="card-meta">
      Tokens: <b>${{caseObj.total_tokens.toLocaleString()}}</b> (in ${{caseObj.input_tokens.toLocaleString()}} / out ${{caseObj.output_tokens.toLocaleString()}})
      &bull; Tools: <b>${{caseObj.tool_calls}}</b> (dupes: <b>${{caseObj.duplicate_tool_calls}}</b>)
      &bull; Expected: <code>${{esc(caseObj.expected_verdict)}}</code>
      &bull; Caught: <code>${{esc(caseObj.discrepancies_found.join(", ") || "none")}}</code>
    </div>
    <div class="waterfall">${{rows}}</div>`;
  el.querySelectorAll(".span-row").forEach(row => {{
    row.addEventListener("click", () => {{
      const sp = caseObj.spans[Number(row.dataset.idx)];
      document.getElementById("inspectorTitle").textContent =
        `${{caseObj.version.toUpperCase()}} Span: ${{sp.name}} (${{sp.op}} | status=${{sp.status}} | ${{sp.duration_ms.toFixed(3)}} ms)`;
      document.getElementById("inspectorBody").textContent = JSON.stringify(sp, null, 2);
    }});
  }});
}}

function renderAll() {{
  renderBanner();
  renderKPIs();
  const cases = STATE.v1.cases || [];
  if (!selectedCase || !cases.some(c => c.case_id === selectedCase)) {{
    selectedCase = cases[0] ? cases[0].case_id : null;
  }}
  document.getElementById("tabs").innerHTML = cases.map(c =>
    `<button class="tab ${{c.case_id === selectedCase ? "active" : ""}}" data-case="${{esc(c.case_id)}}">${{esc(c.case_id)}}</button>`
  ).join("");
  document.querySelectorAll(".tab").forEach(btn => {{
    btn.addEventListener("click", () => {{ selectedCase = btn.dataset.case; renderAll(); }});
  }});
  const c1 = cases.find(c => c.case_id === selectedCase);
  const c2 = (STATE.v2.cases || []).find(c => c.case_id === selectedCase);
  const maxDur = Math.max(c1 ? c1.duration_ms : 1, c2 ? c2.duration_ms : 1, 0.1);
  renderCard("cardV1", "v1 (Buggy Baseline)", c1, maxDur);
  renderCard("cardV2", "v2 (Trace-Driven Fix)", c2, maxDur);
}}

function attachLoader(id, key) {{
  document.getElementById(id).addEventListener("change", evt => {{
    const file = evt.target.files[0];
    if (!file) return;
    file.text().then(txt => {{ STATE[key] = JSON.parse(txt); renderAll(); }});
  }});
}}
attachLoader("fileV1", "v1");
attachLoader("fileV2", "v2");
renderAll();
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    return out_path


def format_vision_comparison_markdown(
    v1_data: dict[str, Any],
    v2_data: dict[str, Any],
    ow_data: dict[str, Any] | None = None,
) -> str:
    """Format Markdown comparison for vision_v1 vs hybrid_v2 (and optional openweight_l4)."""
    s1 = v1_data["summary"]
    s2 = v2_data["summary"]
    so = ow_data["summary"] if ow_data else None
    modes = {v1_data.get("mode", "unknown"), v2_data.get("mode", "unknown")}
    if ow_data:
        modes.add(ow_data.get("mode", "unknown"))
    banner = (
        "> **NOTE (DRY-RUN):** Offline simulated metrics from `MockVisionBackend`. "
        "Re-run without `--dry-run` for real Gemini/Sentry measurements.\n\n"
        if "dry-run" in modes
        else ""
    )

    if so is not None:
        header = "| Metric | vision_v1 (Baseline) | hybrid_v2 (Tools) | Delta (v1→v2) | openweight_l4 (Qwen2.5-VL) |"
        sep = "|---|---:|---:|---:|---:|"
    else:
        header = "| Metric | vision_v1 (Baseline) | hybrid_v2 (Tools) | Delta (v1→v2) |"
        sep = "|---|---:|---:|---:|"

    def row(label: str, a: str, b: str, delta: str, c: str | None = None) -> str:
        if so is not None:
            return f"| {label} | {a} | {b} | {delta} | {c if c is not None else 'n/a'} |"
        return f"| {label} | {a} | {b} | {delta} |"

    lines = [
        banner + f"### InvoiceGuard Multimodal Comparison (`{v1_data.get('model')}` | `{v1_data.get('release')}` vs `{v2_data.get('release')}`)",
        "",
        header,
        sep,
        row(
            "Accuracy",
            f"{s1['accurate_cases']}/{s1['total_cases']} ({s1['accuracy_pct']:.1f}%)",
            f"{s2['accurate_cases']}/{s2['total_cases']} ({s2['accuracy_pct']:.1f}%)",
            f"{s2['accuracy_pct'] - s1['accuracy_pct']:+.1f} pp",
            f"{so['accurate_cases']}/{so['total_cases']} ({so['accuracy_pct']:.1f}%)" if so else None,
        ),
        row(
            "Silent lies",
            f"{s1.get('silent_lies', 0)} ({s1.get('silent_lie_rate_pct', 0.0):.1f}%)",
            f"{s2.get('silent_lies', 0)} ({s2.get('silent_lie_rate_pct', 0.0):.1f}%)",
            f"{s2.get('silent_lies', 0) - s1.get('silent_lies', 0):+d}",
            f"{so.get('silent_lies', 0)} ({so.get('silent_lie_rate_pct', 0.0):.1f}%)" if so else None,
        ),
        row(
            "Verifier agrees",
            str(s1.get("verifier_agrees", 0)),
            str(s2.get("verifier_agrees", 0)),
            f"{s2.get('verifier_agrees', 0) - s1.get('verifier_agrees', 0):+d}",
            str(so.get("verifier_agrees", 0)) if so else None,
        ),
        row(
            "Schema errors (recovered)",
            str(s1.get("schema_errors", 0)),
            str(s2.get("schema_errors", 0)),
            f"{s2.get('schema_errors', 0) - s1.get('schema_errors', 0):+d}",
            str(so.get("schema_errors", 0)) if so else None,
        ),
        row(
            "Input tokens",
            f"{s1['input_tokens']:,}",
            f"{s2['input_tokens']:,}",
            _pct_delta(s1["input_tokens"], s2["input_tokens"]),
            f"{so['input_tokens']:,}" if so else None,
        ),
        row(
            "Output tokens",
            f"{s1['output_tokens']:,}",
            f"{s2['output_tokens']:,}",
            _pct_delta(s1["output_tokens"], s2["output_tokens"]),
            f"{so['output_tokens']:,}" if so else None,
        ),
        row(
            "Total tokens",
            f"{s1['total_tokens']:,}",
            f"{s2['total_tokens']:,}",
            _pct_delta(s1["total_tokens"], s2["total_tokens"]),
            f"{so['total_tokens']:,}" if so else None,
        ),
        row(
            "Tool calls",
            str(s1["tool_calls"]),
            str(s2["tool_calls"]),
            _pct_delta(s1["tool_calls"], s2["tool_calls"]),
            str(so["tool_calls"]) if so else None,
        ),
        row(
            "Total latency (ms)",
            f"{s1['total_duration_ms']:.2f}",
            f"{s2['total_duration_ms']:.2f}",
            _pct_delta(s1["total_duration_ms"], s2["total_duration_ms"]),
            f"{so['total_duration_ms']:.2f}" if so else None,
        ),
        "",
        "#### Per-Failure-Class Breakdown",
        "",
        "| Failure Class | v1 Accurate | v1 Silent Lies | v2 Accurate | v2 Silent Lies | v2 Tokens |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    bc1 = s1.get("by_failure_class") or {}
    bc2 = s2.get("by_failure_class") or {}
    classes = sorted(set(bc1.keys()) | set(bc2.keys()))
    for fc in classes:
        a = bc1.get(fc, {})
        b = bc2.get(fc, {})
        lines.append(
            f"| `{fc}` | {a.get('accurate', 0)}/{a.get('total', 0)} | {a.get('silent_lies', 0)} | "
            f"{b.get('accurate', 0)}/{b.get('total', 0)} | {b.get('silent_lies', 0)} | {b.get('total_tokens', 0):,} |"
        )
    return "\n".join(lines) + "\n"


def _parse_scans_arg(value: str, scans_dir: Path | None = None) -> list[str]:
    from .scan_renderer import REPRESENTATIVE_6_SCANS, list_scans

    cleaned = value.strip().lower()
    if cleaned == "all":
        return list_scans(scans_dir=scans_dir)
    if cleaned == "rep6":
        return list(REPRESENTATIVE_6_SCANS)
    return [item.strip() for item in value.split(",") if item.strip()]


def _resolve_dotenv_path() -> Path:
    """Resolve .env path: INVOICEGUARD_ENV_FILE -> ~/.invoiceguard.env -> PACKAGE_ROOT/.env."""
    override = os.environ.get("INVOICEGUARD_ENV_FILE", "").strip()
    if override:
        return Path(override)
    home_env = Path.home() / ".invoiceguard.env"
    if home_env.is_file():
        return home_env
    return PACKAGE_ROOT / ".env"


def _parse_cases_arg(value: str) -> list[str]:
    if value.strip().lower() == "all":
        return list_cases()
    return [item.strip() for item in value.split(",") if item.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="invoiceguard", description="InvoiceGuard Sentry Agent Tracing benchmark CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run InvoiceGuard v1, v2, or both benchmark suites")
    run_p.add_argument("--version", choices=["v1", "v2", "both"], default="both")
    run_p.add_argument("--cases", default="all", help="'all' or comma-separated case IDs")
    run_p.add_argument("--model", default=DEFAULT_MODEL)
    run_p.add_argument("--dry-run", action="store_true", help="Use offline MockLLMBackend (NOT live Gemini/Sentry metrics)")
    run_p.add_argument("--out-dir", type=Path, default=PACKAGE_ROOT / "traces_out")
    run_p.add_argument("--release", default="invoiceguard@0.1.0")
    run_p.add_argument("--environment", default="dev")

    cmp_p = sub.add_parser("compare", help="Output Markdown Before/After comparison table")
    cmp_p.add_argument("v1_json", type=Path)
    cmp_p.add_argument("v2_json", type=Path)

    rv_p = sub.add_parser("run-vision", help="Run multimodal Vision-OCR benchmark (vision_v1 / hybrid_v2)")
    rv_p.add_argument("--version", choices=["vision_v1", "hybrid_v2", "both"], default="both")
    rv_p.add_argument("--scans", default="all", help="'all', 'rep6', or comma-separated scan IDs")
    rv_p.add_argument("--model", default=DEFAULT_MODEL)
    rv_p.add_argument("--dry-run", action="store_true", help="Use offline MockVisionBackend (NOT live Gemini/Sentry metrics)")
    rv_p.add_argument("--no-resume", action="store_true", help="Ignore existing incremental checkpoint file")
    rv_p.add_argument("--out-dir", type=Path, default=PACKAGE_ROOT / "traces_out")
    rv_p.add_argument("--scans-dir", type=Path, default=None)
    rv_p.add_argument("--environment", default="dev")

    cv_p = sub.add_parser("compare-vision", help="Output Markdown comparison for vision_v1 vs hybrid_v2")
    cv_p.add_argument("v1_json", type=Path)
    cv_p.add_argument("v2_json", type=Path)
    cv_p.add_argument("--openweight", type=Path, default=None, help="Optional openweight_l4 trace JSON")

    demo_p = sub.add_parser("build-demo", help="Generate zero-dependency interactive demo/index.html")
    demo_p.add_argument("--traces-dir", type=Path, default=PACKAGE_ROOT / "traces_out")
    demo_p.add_argument("--scans-dir", type=Path, default=PACKAGE_ROOT / "scans")
    demo_p.add_argument("--out", type=Path, default=PACKAGE_ROOT / "demo" / "index.html")

    return parser


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a UTF-8 .env file without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> int:
    _load_dotenv(_resolve_dotenv_path())
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        paths = run_benchmark(
            version=args.version,
            case_ids=_parse_cases_arg(args.cases),
            model=args.model,
            dry_run=args.dry_run,
            output_dir=args.out_dir,
            release=args.release,
            environment=args.environment,
        )
        for ver, path in paths.items():
            data = json.loads(path.read_text(encoding="utf-8"))
            s = data["summary"]
            tag = "[DRY-RUN]" if args.dry_run else "[LIVE]"
            print(
                f"{tag} {ver}: saved {path} | "
                f"accuracy={s['accurate_cases']}/{s['total_cases']} ({s['accuracy_pct']:.1f}%) | "
                f"tokens={s['total_tokens']} | tools={s['tool_calls']} | dupes={s['duplicate_tool_calls']}"
            )
        return 0

    if args.command == "compare":
        v1_data = json.loads(args.v1_json.read_text(encoding="utf-8"))
        v2_data = json.loads(args.v2_json.read_text(encoding="utf-8"))
        print(format_comparison_markdown(v1_data, v2_data), end="")
        return 0

    if args.command == "run-vision":
        paths = run_vision_benchmark(
            version=args.version,
            scan_ids=_parse_scans_arg(args.scans, scans_dir=args.scans_dir),
            model=args.model,
            dry_run=args.dry_run,
            resume=not args.no_resume,
            output_dir=args.out_dir,
            scans_dir=args.scans_dir,
            environment=args.environment,
        )
        for ver, path in paths.items():
            data = json.loads(path.read_text(encoding="utf-8"))
            s = data["summary"]
            tag = "[DRY-RUN]" if args.dry_run else "[LIVE]"
            print(
                f"{tag} {ver} ({data.get('release')}): saved {path} | "
                f"accuracy={s['accurate_cases']}/{s['total_cases']} ({s['accuracy_pct']:.1f}%) | "
                f"silent_lies={s.get('silent_lies', 0)} | schema_errors={s.get('schema_errors', 0)} | "
                f"tokens={s['total_tokens']} | tools={s['tool_calls']}"
            )
        return 0

    if args.command == "compare-vision":
        v1_data = json.loads(args.v1_json.read_text(encoding="utf-8"))
        v2_data = json.loads(args.v2_json.read_text(encoding="utf-8"))
        ow_data = json.loads(args.openweight.read_text(encoding="utf-8")) if args.openweight else None
        print(format_vision_comparison_markdown(v1_data, v2_data, ow_data), end="")
        return 0

    if args.command == "build-demo":
        try:
            from .demo_builder import build_vision_demo_html  # type: ignore[import-not-found]
        except ImportError:
            out = build_demo_html(args.traces_dir, args.out)
        else:
            out = build_vision_demo_html(args.traces_dir, args.scans_dir, args.out)
        print(f"Built interactive span waterfall demo: {out}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
