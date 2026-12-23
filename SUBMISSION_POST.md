---
title: "Catching 9 Unscripted Silent Lies Across 3 Vision Agent Releases with Sentry Agent Tracing"
published: false
description: "How Sentry SDK 3.1.0 Agent Tracing exposed a 37.5% silent-lie rate in raw Vision OCR audits, drove a 24/24 hybrid Decimal-verified fix, and caught a real Qwen2.5-VL-7B SchemaValidationError on Colab L4."
tags: devchallenge, sentrychallenge, ai, sentry
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

Built by **Angelo** (`DAJabonite` / Sentry org `angelo-jabonite`).

## What I Built

**InvoiceGuard** is a multimodal invoice-auditing agent built for small operations and bookkeeping teams who run messy scanned invoices through AI instead of re-keying them manually.

When you feed a raw invoice PNG to a vision model and ask *"is this invoice clean?"*, the failure mode is rarely a crash. It is a **silent lie**: the model confidently returns `CLEAN` on an invoice with a swapped digit, skewed row total, European comma-decimal error, dropped accounting credit, or smudged `"N/A"` total.

To measure that honestly without synthetic mocks or hand-picked prompts, I built a deterministic 24-scan benchmark (`1000x1300` RGB synthetic PNGs, seed `20261223`, zero real PII, invented vendors only) across **6 failure classes** (4 scans each):

1. `clean_baseline` (`scan_01`–`scan_04`) — clean USD control invoices.
2. `skewed_rotated` (`scan_05`–`scan_08`) — 7°–16° rotated scans with border shadows (3 planted math errors, 1 clean).
3. `low_contrast_noise` (`scan_09`–`scan_12`) — faded thermal look, coffee stains, blur, and subtle digit swaps like `$582` vs `$588` (3 errors, 1 clean).
4. `eu_decimal_locale` (`scan_13`–`scan_16`) — European `1.250,50 €` comma-decimals (3 errors, 1 clean).
5. `accounting_parens_credit` (`scan_17`–`scan_20`) — negative credit memos `($120.00)` / `₱` currency (3 errors, 1 clean).
6. `corrupted_missing_cell` (`scan_21`–`scan_24`) — smudged/unreadable `"N/A"` totals requiring `NEEDS_HUMAN_REVIEW`.

Ground truth lives in a salted SHA-256-sealed `scans/oracle_sealed.json` that no agent tool can read. After every audit, an independent verifier span (`invoiceguard.verify`) hashes the oracle payload, checks agreement, and flags `silent_lie = true` (`SpanStatus.ERROR`) whenever the agent claims `CLEAN` on a defective or unreadable scan.

I traced **three live releases** side by side (**54 canonical benchmark runs** total):

| Release | Model / Runtime | Toolset | Scope |
|---|---|---|---|
| `invoiceguard@1.0.0-vision` | `gemini-3.5-flash-lite` (`google-genai`) | `submit_audit_verdict` only (raw full-page PNG baseline) | 24 scans |
| `invoiceguard@2.0.0-hybrid` | `gemini-3.5-flash-lite` (`google-genai`) | `inspect_scan_quality` + `deskew_and_crop_region` (Pillow) + strict `Decimal` `cross_foot_verify` + `submit_audit_verdict` | 24 scans |
| `invoiceguard@2.0.0-openweight-l4` | `Qwen/Qwen2.5-VL-7B-Instruct` (Apache-2.0, Colab L4 `bfloat16`) | Exact same 4 tools on a single-pass deskewed crop | 6 representative scans (`scan_01/05/09/13/17/21`) |

## Demo

- **Interactive Web App (GitHub Pages):** https://dajabonite.github.io/invoiceguard-sentry-agent/
- Zero-dependency, self-contained HTML explorer (`demo/index.html`) showing the actual scanned invoice PNG, toggleable **Deskewed / Crop** previews from `v2` tool spans, live KPI recomputation by failure class / **Silent Lies Only**, and expandable span waterfalls across all 3 releases (`1.0.0-vision`, `2.0.0-hybrid`, and `2.0.0-openweight-l4`). Judges can also drop in any local trace JSON file.

## Code

- **Public Repository:** https://github.com/DAJabonite/invoiceguard-sentry-agent *(MIT License)*
- Includes the deterministic scan renderer (`invoiceguard/scan_renderer.py`), pure-Pillow vision & strict `Decimal` tools (`invoiceguard/vision_tools.py`), Sentry SDK 3.1.0 instrumentation (`invoiceguard/tracing.py`), multi-turn Gemini harness (`invoiceguard/agent.py`), open-weight Colab L4 runner (`invoiceguard/openweight_runner.py` + `colab/invoiceguard_openweight_l4.ipynb`), CLI (`run-vision`, `compare-vision`, `build-demo`), and offline pytest suite.

## How I Traced My Agent with Sentry

Everything is instrumented directly with **`sentry-sdk==3.1.0`** and **`GoogleGenAIIntegration`**:

- **SDK Initialization:** `traces_sample_rate=1.0`, `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`, `integrations=[GoogleGenAIIntegration()]`, and a distinct `release` + `release_track` scope tag per benchmark track (`invoiceguard@1.0.0-vision`, `invoiceguard@2.0.0-hybrid`, `invoiceguard@2.0.0-openweight-l4`).
- **Span Hierarchy:**
  - `gen_ai.invoke_agent` root span per scan inside an isolated `sentry_sdk.new_scope()` + `sentry_sdk.new_trace()`, bound to a per-scan `gen_ai.conversation.id` via `sentry_sdk.ai.set_conversation_id()`.
  - `gen_ai.chat` spans — automatic via `GoogleGenAIIntegration` for Gemini (`usage_metadata` token counts including cached input tokens) and manual with exact Hugging Face tokenizer counts (`gen_ai.provider.name="huggingface_local"`) for `Qwen/Qwen2.5-VL-7B-Instruct`.
  - `gen_ai.execute_tool` sibling spans wrapping all Python tools with `gen_ai.tool.input`, `gen_ai.tool.output`, and `tool.outcome` (`ok` | `schema_error` | `math_mismatch` | `escalated`). On `SchemaValidationError`, the span flips to `SpanStatus.ERROR`, calls `sentry_sdk.capture_exception(exc)`, and returns a structured error payload instead of swallowing the failure.
  - Custom `invoiceguard.verify` oracle span recording `invoice.scan_id`, `invoice.failure_class`, `invoice.skew_deg`, `invoice.dpi`, `invoice.agent_claimed_clean`, `invoice.verifier_agree`, `invoice.silent_lie`, and `invoice.oracle_sha256_verified`. It sets `span.status = SpanStatus.ERROR` whenever `silent_lie` is `true`, turning invisible wrong verdicts into searchable Sentry trace errors.

> **Real `sentry-sdk==3.1.0` API gotchas found while building:** `start_transaction`, `Span.set_status()`, and `Span.set_data()` were removed in 3.x. InvoiceGuard uses `sentry_sdk.start_span()`, `span.set_attribute()`, and `span.status = SpanStatus.ERROR` (only `"ok"` and `"error"` are accepted via `SpanStatus`). Also, `NoOpSpan` exposes a read-only `status` property when running without a DSN, so the helper guards against `isinstance(span, NoOpSpan)`.

## What the Traces Showed

### 3-Release Canonical Live Comparison (54 Runs)

Exact numbers read from `traces_out/latest_vision_v1_live.json`, `traces_out/latest_hybrid_v2_live.json`, and `traces_out/latest_openweight_l4_live.json` (`sentry-sdk==3.1.0`, zero mocked metrics):

| Metric | `1.0.0-vision` (`gemini-3.5-flash-lite`) | `2.0.0-hybrid` (`gemini-3.5-flash-lite`) | Delta (v1 → v2) | `2.0.0-openweight-l4` (`Qwen2.5-VL-7B`) |
|---|---:|---:|---:|---:|
| Scans evaluated | 24 | 24 | — | 6 (`rep6`) |
| Accuracy (`verifier_agree`) | 14/24 (**58.3%**) | 24/24 (**100.0%**) | **+41.7 pp** | 5/6 (**83.3%**) |
| **Silent lies (`CLEAN` on defect)** | **9 (37.5%)** | **0 (0.0%)** | **-9** | **0 (0.0%)** |
| Expected error codes caught | 1/22 | 22/22 | +21 | 6/8 |
| Real `SchemaValidationError` caught | 0 | 0 | 0 | **1** (`INVOICEGUARD-3`) |
| Input tokens | 35,730 | 310,258 | +768.3% | 7,795 |
| Output tokens | 5,438 | 13,886 | +155.4% | 2,258 |
| Total tokens | 41,168 | 324,144 | **+687.4% (7.9×)** | 10,053 |
| Avg tokens / scan | 1,715 | 13,506 | +687.4% | **1,676 (8.1× fewer than v2)** |
| Tool calls | 24 | 96 | +300.0% | 24 |
| Total latency (ms) | 108,523.29 | 446,502.29 | +311.4% | 144,928.08 |
| Avg latency / scan | 4.52 s | 18.60 s | +311.4% | 24.15 s |

> **Transparency disclosures:**
> 1. **Gemini Free-Tier pacing:** Wall-clock latency on `1.0.0-vision` and `2.0.0-hybrid` includes **`4.2s` client-side Free-Tier 15-RPM request pacing** between API calls. Model inference itself averaged **`2.61s`** (`5.87s` P95) in Sentry's Model Details view.
> 2. **24H Sentry UI aggregates vs 54 canonical runs:** Screenshot `04_releases_traces_compare.png` shows **58** `invoiceguard.verify` spans (`26` `2.0.0-hybrid`, `26` `1.0.0-vision`, `6` `2.0.0-openweight-l4`) because **4 earlier smoke-test runs** sit inside the same 24H window alongside the 54 canonical benchmark runs. Likewise, `01_ai_agents_overview.png` and `02_model_details.png` (`223` LLM calls, `656,972` tokens, `$0.231` estimated Gemini API cost; `$0.00` actual spend on Gemini Free Tier) aggregate the full 24H project history.

### Per-Failure-Class Breakdown (`1.0.0-vision` vs `2.0.0-hybrid`)

| Failure Class | `1.0.0-vision` Accurate | `1.0.0-vision` Silent Lies | `2.0.0-hybrid` Accurate | `2.0.0-hybrid` Silent Lies | `2.0.0-hybrid` Tokens |
|---|---:|---:|---:|---:|---:|
| `clean_baseline` | 4/4 | 0 | 4/4 | 0 | 53,343 |
| `skewed_rotated` | 2/4 | 2 (50%) | 4/4 | 0 | 54,364 |
| `low_contrast_noise` | **1/4** | **3 (75%)** | **4/4** | **0** | 54,391 |
| `eu_decimal_locale` | 2/4 | 2 (50%) | 4/4 | 0 | 54,238 |
| `accounting_parens_credit` | 3/4 | 1 (25%) | 4/4 | 0 | 53,927 |
| `corrupted_missing_cell` | 2/4 | 1 (25%) | 4/4 | 0 | 53,881 |

*(On `scan_24` in `corrupted_missing_cell`, `1.0.0-vision` returned `DISCREPANCIES_FOUND` instead of `NEEDS_HUMAN_REVIEW` — inaccurate, though not a silent `CLEAN` lie — accounting for the 10th miss alongside 9 silent lies.)*

### Three Findings Sentry Traces Surfaced Immediately

1. **Unscripted 37.5% silent-lie rate in pure Vision (`scan_09` case study):** On `scan_09` (`low_contrast_noise`, `dpi: 150`, `skew_deg: 1.8`), **`1.0.0-vision`** (`05_v1_silent_lie_waterfall.png`, trace `8d5b987827ef`, `4.44s`) returned `CLEAN` with the summary *"All line items correctly multiply QTY by UNIT PRICE to equal LINE TOTAL"*. Zero HTTP errors, zero tool crashes — only `invoiceguard.verify` caught **`invoice.silent_lie: true`** and flipped the span to error. In **`2.0.0-hybrid`** (`06_v2_hybrid_catch_waterfall.png`, trace `812d931530db`, `18.89s`), the exact same `scan_09` flowed through `inspect_scan_quality` (`91.80ms`), `deskew_and_crop_region` (`142.42ms`), and `cross_foot_verify` (`0.15ms`), catching **both** `ROW_MATH_MISMATCH` (`PoE Injector Industrial`: `$588.00` stated vs `3 × $194.00 = $582.00`, `+$6.00`) and `SUBTOTAL_MISMATCH` (`$1,166.00` vs `$1,160.00`).
2. **Real `SchemaValidationError` on open-weight EU decimals (`INVOICEGUARD-3`):** On Colab L4, `Qwen/Qwen2.5-VL-7B-Instruct` achieved **5/6 (83.3%)** with **0 silent lies** and caught `scan_09` cleanly. On `scan_13` (`eu_decimal_locale`, `07_openweight_l4_waterfall.png`, trace `d94c278e97ff`), it OCR'd `"1.250,50 €"` with a comma in place of the dot thousands separator, passing **`rows[0].unit_price: "1,250,50 €"`** (and `line_total: "2,490,00 €"`) to `cross_foot_verify`. Instead of silently coercing it or guessing `CLEAN`, the strict `Decimal` validator raised `SchemaValidationError`:
   > `Ambiguous comma placement in 'rows[0].unit_price': '1,250,50 €'`
   Sentry linked it directly as issue **`INVOICEGUARD-3`** inside the `gen_ai.execute_tool` span (`737.54ms`), and the runner safely escalated `scan_13` to **`NEEDS_HUMAN_REVIEW`** (`SCHEMA_EXTRACTION_FAILED`, `silent_lie: false`).
3. **The 7.9× token tax of naive multimodal history (and the exact fix):** Fixing accuracy from `58.3%` to `100.0%` cost **`324,144` tokens vs `41,168` (`+687.4%` / `7.9×`)** on `2.0.0-hybrid`. Sentry traces made the reason obvious: **both the raw full-page PNG and the cropped/deskewed PNG stayed attached inside the 4-turn Gemini chat history**, re-sending image tokens on every turn (`~13,506` tok/scan). By contrast, `2.0.0-openweight-l4` deskewed first and ran a single-pass crop (`1` LLM turn/scan), spending **`1,676` tok/scan — `8.1×` fewer tokens/scan** than `2.0.0-hybrid`. **Next optimization:** evict the raw PNG from conversation history after `deskew_and_crop_region` runs (or run deterministic Pillow deskew/crop before turn 1), keeping `24/24` accuracy while cutting input tokens drastically.

## Traces and Screenshots

1. **AI Agents Overview (`Dashboards / AI Agents Overview`, 24H)** — All 3 models live in one project: `223` LLM calls (`216` `gemini-3.5-flash-lite`, `6` `Qwen/Qwen2.5-VL-7B-Instruct`, `1` `gemini-2.5-flash`), `656,972` total tokens (`10,053` Qwen), and `209` tool calls.
   ![Sentry AI Agents Overview showing Gemini and Qwen2.5-VL-7B-Instruct](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/01_ai_agents_overview.png)

2. **AI Agents Model Details (24H)** — `$0.231` estimated API cost across 24H history (`$0.00` real spend on Free Tier), `gemini-3.5-flash-lite` at `2.61s` avg / `5.87s` P95 (`79K` cached input tokens), and `Qwen/Qwen2.5-VL-7B-Instruct` on Colab L4 at `23.63s` avg / `27.32s` P95 (`0` model errors).
   ![Sentry AI Agents Model Details](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/02_model_details.png)

3. **AI Agents Tool Details (24H)** — `submit_audit_verdict` (`58` calls, `0.08ms` avg), `deskew_and_crop_region` (`32` calls, `174.19ms` avg), `inspect_scan_quality` (`32` calls, `129.73ms` avg), and `cross_foot_verify` (`32` calls, `0.28ms` P95, **`1` real error** from `INVOICEGUARD-3`).
   ![Sentry AI Agents Tool Details highlighting cross_foot_verify error](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/03_tool_details.png)

4. **Release Comparison (`Explore > Traces`, `span.op is invoiceguard.verify`)** — Side-by-side release status breakdown across **58** spans (54 canonical + 4 earlier smoke tests): `2.0.0-hybrid` (`26` ok, **0** error), `1.0.0-vision` (`16` ok, **`10` error**), and `2.0.0-openweight-l4` (`6` ok, **0** silent lies).
   ![Sentry Traces aggregate comparing all three releases](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/04_releases_traces_compare.png)

5. **Before — `1.0.0-vision` Silent Lie on `scan_09` (Trace `8d5b987827ef`)** — `4.44s` total, `0` issues, `submit_audit_verdict` returns `CLEAN`, and `invoiceguard.verify` catches **`invoice.silent_lie: true`** / **`invoice.verifier_agree: false`** on `low_contrast_noise` (`dpi: 150`, `skew_deg: 1.8`, `oracle_sha256_verified: true`).
   ![v1 vision silent lie waterfall on scan_09](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/05_v1_silent_lie_waterfall.png)

6. **After — `2.0.0-hybrid` Catch on the Exact Same `scan_09` (Trace `812d931530db`)** — `18.89s`, `14` spans: `inspect_scan_quality` (`91.80ms`) -> `deskew_and_crop_region` (`142.42ms`) -> `cross_foot_verify` (`0.15ms`) -> `submit_audit_verdict` (`0.06ms`). `invoiceguard.verify` records `DISCREPANCIES_FOUND`, **`invoice.silent_lie: false`**, and **`invoice.verifier_agree: true`**.
   ![v2 hybrid catch waterfall on scan_09](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/06_v2_hybrid_catch_waterfall.png)

7. **Open-Weight L4 — `Qwen/Qwen2.5-VL-7B-Instruct` on `scan_13` (Trace `d94c278e97ff`)** — `23.02s`, `7` spans, `1` linked Sentry issue **`INVOICEGUARD-3`** (`SchemaValidationError`: `Ambiguous comma placement in 'rows[0].unit_price': '1,250,50 €'`). Escalated cleanly to `NEEDS_HUMAN_REVIEW` with zero silent lies.
   ![Open-weight L4 waterfall capturing INVOICEGUARD-3 SchemaValidationError](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/07_openweight_l4_waterfall.png)

8. **Conversations View (`Agents > Conversations`, 24H)** — Per-scan `gen_ai.conversation.id` grouping across both `invoiceguard-openweight-l4-scan_*` (`scan_13` flagged with `1` error icon) and `invoiceguard-hybrid_v2-scan_*` (`4` messages, `<$0.01`, `0` errors), complete with tool pills.
   ![Sentry Conversations view grouped by conversation ID](https://raw.githubusercontent.com/DAJabonite/invoiceguard-sentry-agent/main/screenshots/08_conversations_view.png)

## Bonus

- **Conversations Grouping Across Commercial & Local Models:** Using `sentry_sdk.ai.set_conversation_id()` inside isolated scopes lets both Gemini multi-turn audits and local Hugging Face L4 runs show up side by side in **Agents > Conversations** (`08_conversations_view.png`), including instant error flame filtering to jump straight to `scan_13`.
- **Single-Pass Open-Weight Baseline on Colab L4:** Running `Qwen/Qwen2.5-VL-7B-Instruct` (`colab/invoiceguard_openweight_l4.ipynb`, Apache-2.0) against the exact same Pillow + `Decimal` tools and Sentry SDK 3.1.0 spans proved two things simultaneously: open-weight 7B VLMs can match 0 silent lies at **`8.1×` fewer tokens/scan**, *and* strict schema validation turns OCR punctuation glitches (`"1,250,50 €"`) into actionable Sentry issues (`INVOICEGUARD-3`) instead of silent balance-sheet errors.
- **Zero-PII Sealed Oracle Tracing:** Turning domain correctness into a first-class Sentry span (`invoiceguard.verify` with SHA-256 tamper verification) caught 9 unscripted silent lies that HTTP status codes, tool error counters, and token dashboards alone would have reported as green.
