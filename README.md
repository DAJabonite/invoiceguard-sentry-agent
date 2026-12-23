# InvoiceGuard

Multimodal invoice-auditing agent instrumented with **Sentry SDK 3.1.0 Agent Tracing**, comparing a pure Vision baseline, a Pillow + strict `Decimal` hybrid agent (`gemini-3.5-flash-lite`), and an open-weight Colab L4 runner (`Qwen/Qwen2.5-VL-7B-Instruct`) across 24 synthetic scanned invoices.

Built by **Angelo** (`DAJabonite`) for the DEV.to Sentry Agent Tracing Challenge (`#sentrychallenge`). Licensed under [MIT](LICENSE).

- **Interactive Demo (GitHub Pages):** https://dajabonite.github.io/invoiceguard-sentry-agent/
- **Repository:** https://github.com/DAJabonite/invoiceguard-sentry-agent

## Architecture

```mermaid
flowchart LR
  Scans["24 Synthetic Invoice PNGs (1000x1300, seed 20261223)"] --> V1["invoiceguard@1.0.0-vision (Gemini raw PNG)"]
  Scans --> V2["invoiceguard@2.0.0-hybrid (Gemini + Pillow + Decimal)"]
  Scans --> L4["invoiceguard@2.0.0-openweight-l4 (Qwen2.5-VL-7B, Colab L4)"]
  V2 --> Tools["inspect_scan_quality -> deskew_and_crop_region -> cross_foot_verify"]
  L4 --> Tools
  V1 --> Oracle["invoiceguard.verify (sealed SHA-256 oracle)"]
  V2 --> Oracle
  L4 --> Oracle
  Oracle --> Sentry["Sentry SDK 3.1.0 (Agents, Models, Tools, Conversations, Issues)"]
  Oracle --> Demo["demo/index.html (zero-dependency explorer)"]
```

## Live 3-Release Benchmark Results (54 Canonical Runs)

Measured directly from `traces_out/latest_vision_v1_live.json`, `traces_out/latest_hybrid_v2_live.json`, and `traces_out/latest_openweight_l4_live.json`:

| Metric | `1.0.0-vision` (`gemini-3.5-flash-lite`) | `2.0.0-hybrid` (`gemini-3.5-flash-lite`) | Delta (v1 -> v2) | `2.0.0-openweight-l4` (`Qwen2.5-VL-7B`) |
|---|---:|---:|---:|---:|
| Scans | 24 | 24 | — | 6 (`rep6`) |
| Accuracy (`verifier_agree`) | 14/24 (58.3%) | 24/24 (100.0%) | +41.7 pp | 5/6 (83.3%) |
| Silent lies (`CLEAN` on defect) | 9 (37.5%) | 0 (0.0%) | -9 | 0 (0.0%) |
| Error codes caught | 1/22 | 22/22 | +21 | 6/8 |
| `SchemaValidationError` caught | 0 | 0 | 0 | 1 (`INVOICEGUARD-3`) |
| Input tokens | 35,730 | 310,258 | +768.3% | 7,795 |
| Output tokens | 5,438 | 13,886 | +155.4% | 2,258 |
| Total tokens | 41,168 | 324,144 | +687.4% (7.9x) | 10,053 |
| Avg tokens / scan | 1,715 | 13,506 | +687.4% | 1,676 (8.1x fewer vs v2) |
| Tool calls | 24 | 96 | +300.0% | 24 |
| Total latency (ms) | 108,523.29 | 446,502.29 | +311.4% | 144,928.08 |
| Avg latency / scan | 4.52 s | 18.60 s | +311.4% | 24.15 s |

> **Notes:**
> - Gemini wall-clock latency includes `4.2s` client-side Free-Tier 15-RPM pacing between requests (`2.61s` avg / `5.87s` P95 model latency in Sentry).
> - `2.0.0-hybrid` consumes `7.9x` more tokens because raw + cropped PNG bytes remain in multi-turn chat history. Evicting the raw image after `deskew_and_crop_region` (as `2.0.0-openweight-l4` does with a single-pass crop) cuts per-scan tokens dramatically.
> - On `scan_13` (`eu_decimal_locale`), `Qwen/Qwen2.5-VL-7B-Instruct` OCR'd `"1.250,50 €"` as `"1,250,50 €"`. Strict `Decimal` validation raised `SchemaValidationError` (`INVOICEGUARD-3`) and escalated safely to `NEEDS_HUMAN_REVIEW` with zero silent lies.

## 24-Scan Synthetic Zero-PII Dataset (6 Failure Classes)

1. `clean_baseline` (`scan_01`–`scan_04`) — clean USD control invoices.
2. `skewed_rotated` (`scan_05`–`scan_08`) — 7°–16° rotation + border shadow.
3. `low_contrast_noise` (`scan_09`–`scan_12`) — faded contrast, coffee stain, blur, digit swap (`$582` vs `$588`).
4. `eu_decimal_locale` (`scan_13`–`scan_16`) — European `1.250,50 €` comma-decimals.
5. `accounting_parens_credit` (`scan_17`–`scan_20`) — negative credits `($120.00)` / `₱`.
6. `corrupted_missing_cell` (`scan_21`–`scan_24`) — smudged `"N/A"` requiring `NEEDS_HUMAN_REVIEW`.

Ground truth is stored in `scans/oracle_sealed.json` with salted SHA-256 verification and never exposed to agent tools.

## Verified `sentry-sdk==3.1.0` Notes

- Initializes with `traces_sample_rate=1.0`, `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`, and `integrations=[GoogleGenAIIntegration()]`.
- Sets per-case `gen_ai.conversation.id` via `sentry_sdk.ai.set_conversation_id()` inside isolated scopes.
- Uses `sentry_sdk.start_span()`, `span.set_attribute()`, and `span.status = SpanStatus.ERROR` (`start_transaction`, `set_status()`, and `set_data()` were removed in Sentry SDK 3.x).
- Tags each benchmark track with a distinct `release` (`invoiceguard@1.0.0-vision`, `invoiceguard@2.0.0-hybrid`, `invoiceguard@2.0.0-openweight-l4`) and emits `invoiceguard.verify` spans that flip to `error` on `silent_lie = true`.

## Setup

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Store API keys **outside the repository** in `~/.invoiceguard.env` (never commit `.env` files inside the repo). Lookup order:

1. `INVOICEGUARD_ENV_FILE`
2. `~/.invoiceguard.env`
3. `<repo>/.env` (local fallback only; gitignored)

```text
GEMINI_API_KEY=<your-gemini-api-key>
SENTRY_DSN=<your-sentry-dsn>
```

## Running Benchmarks & Demo

### Offline Tests & Dry-Run (No API Keys Required)

```powershell
python -m pytest tests\ -q
python -m invoiceguard run-vision --version both --scans rep6 --dry-run
```

### Live Gemini + Sentry Traces

```powershell
python -m invoiceguard run-vision --version both --scans all --model gemini-3.5-flash-lite
python -m invoiceguard compare-vision traces_out\latest_vision_v1_live.json traces_out\latest_hybrid_v2_live.json --openweight traces_out\latest_openweight_l4_live.json
```

### Open-Weight L4 Run (Google Colab)

Open `colab/invoiceguard_openweight_l4.ipynb` on a Colab L4 runtime, add `SENTRY_DSN` in Colab Secrets, and run all cells to generate `latest_openweight_l4_live.json` on the 6 representative scans using `Qwen/Qwen2.5-VL-7B-Instruct`.

### Rebuild Interactive Web Demo

```powershell
python -m invoiceguard build-demo
```

`build-demo` prefers multimodal live traces (`latest_vision_v1_live.json`, `latest_hybrid_v2_live.json`, optional `latest_openweight_l4_live.json`), embeds them into a single zero-dependency `demo/index.html`, and links local PNGs from `scans/` and `scans/crops/`.

## Project Structure

- `invoiceguard/scan_renderer.py` — Deterministic 24-scan PNG renderer + sealed SHA-256 oracle verifier.
- `invoiceguard/vision_tools.py` — `inspect_scan_quality`, `deskew_and_crop_region`, strict `Decimal` `cross_foot_verify`, `submit_audit_verdict`, and `SchemaValidationError`.
- `invoiceguard/tracing.py` — Sentry SDK 3.1.0 Agent Tracing wrapper, `invoiceguard.verify`, and `TraceRecorder`.
- `invoiceguard/agent.py` — Multi-turn `vision_v1` / `hybrid_v2` Gemini harness, checkpoint `--resume`, and offline `MockVisionBackend`.
- `invoiceguard/openweight_runner.py` — `Qwen/Qwen2.5-VL-7B-Instruct` Colab L4 runner emitting matching Sentry 3.1.0 spans.
- `invoiceguard/demo_builder.py` — Zero-dependency `demo/index.html` generator.
- `invoiceguard/cli.py` — `run-vision`, `compare-vision`, `build-demo`, and legacy `run`/`compare` subcommands.
- `colab/invoiceguard_openweight_l4.ipynb` — Colab L4 notebook for the open-weight track.
- `scans/` — 24 synthetic PNGs, public `manifest.json`, `oracle_sealed.json`, and generated `crops/`.
- `screenshots/` — 8 verified Sentry UI captures (`01`–`08`) backing `SUBMISSION_POST.md`.
- `demo/index.html` — Self-contained interactive waterfall & scan explorer for GitHub Pages.
- `tests/` — Offline unit and contract test suite.
- `SUBMISSION_POST.md` — Final DEV.to `#sentrychallenge` submission post.
