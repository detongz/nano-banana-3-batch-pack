# Nano Banana 3 Batch Pack (`gemini-nano-banana-3`)

A pure-stdlib Python 3.8+ batch runner for **Nano Banana 3** (`gemini-nano-banana-3`) on HopBase's OpenAI-compatible Images API. No `pip install`, no SDK version drift — just `urllib`, `json`, and `base64`.

Generate 100 1K product images in tier-legal batches (10 batches of 10), pass up to 14 reference images on `/v1/images/generations`, and print the real `usage.cost_usd` deducted for every batch.

## Run it on HopBase (30 seconds)

**Primary CTA — direct to account registration (referral code attached):**

👉 **[Create a HopBase account](https://api.hop-base.com/login?tab=register&inv=d8cb8ays&utm_source=github&utm_medium=readme&utm_campaign=nb3_batch_400_params)**

Check Terms → Google/GitHub 1-click

*Partner/referral disclosure: the link above is a referral link — I may earn a commission if you sign up and use HopBase through it, at no extra cost to you; your rates and pricing do not change.*

Prefer no referral code: [clean link without referral code](https://hop-base.com/)

After signing in, create an API key in a **Gemini image group** (for example **Gemini Value (AI Studio)** or **Gemini Official Direct (Enterprise)**). `gemini-nano-banana-3` must be visible to that key — the script checks this for **$0** with `GET /v1/models` before sending any paid generation request.

## Why this script exists: 4 parameters that return an instant HTTP 400

Copying defaults from GPT Image or another image API breaks on `gemini-nano-banana-3`. This runner blocks all four **locally before any network call**, even under `--dry-run`:

| # | Payload pattern | Result if sent to API | Fix applied here |
| --- | --- | --- | --- |
| 1 | `"background": "transparent"` | **HTTP 400** — Gemini image models cannot output transparent images (`background=transparent is not supported`) | Blocked locally. Describe an opaque background in `prompt` (or knock out the background yourself after saving). |
| 2 | `"mask": ...` (key present at all) | **HTTP 400** — `mask is not supported for Gemini image models` | Blocked locally. Describe the area to change in `prompt` (for example: *"Change only the shoe color to matte black; keep background unchanged"*). |
| 3 | `"stream": true` | **HTTP 400** — `Gemini image generation does not support stream=true` | Blocked locally. Synchronous non-streaming JSON only (`stream` omitted from wire payload). |
| 4 | `n` above tier cap | **HTTP 400** — response size limit: **1K ≤ 10, 2K ≤ 5, 4K ≤ 2** (`n=... is too large for ... output`) | Blocked locally. `--total 100` automatically splits into tier-legal batches; an explicit `--n` above the cap is rejected. |

Extra guards that also save failed requests:
- **Prompt non-empty**: blank / whitespace-only prompts are 400; caught locally.
- **Up to 14 reference images**: `images` accepts up to **14** items (http(s) URLs, `data:image/...;base64,...` strings, or local file paths that the script base64-encodes for you). More than 14 is caught locally. Reference images go directly on **`POST /v1/images/generations`** — you never need `/v1/images/edits` (which returns 404 on Gemini Official Direct groups), and you avoid the `/v1/chat/completions` image bridge that keeps only the first 6 reference images. `images` wins over `image`, matching the gateway rule.
- **60 MB JSON body limit**: bodies over 60 MB return 413 (`request_too_large`); checked locally.
- **`image_size` over `size`**: sends explicit `image_size` (`1K` / `2K` / `4K`) instead of `size`, so a `WIDTHxHEIGHT` string can never silently downscale your tier. Saves using `data[].mime_type` / magic bytes (`image/jpeg` → `.jpg`, `image/png` → `.png`, `image/webp` → `.webp`).
- **Keep-alive 200 trap**: long generations can send HTTP 200 headers early and then carry an `error` in the JSON body. The runner inspects the parsed body (`"error"` key, item count, `b64_json`), never trusting status 200 alone. Read timeout defaults to 300s.

## Price math and what you actually pay (`usage.cost_usd`)

Public base list prices from `https://api.hop-base.com/api/v1/models/pricing` (verified 2026-12-25, HTTP 200 JSON):

| `image_size` | Base list price per image | Per-request `n` cap | 100 images (base list) | Auto-split batches for 100 |
| --- | --- | --- | --- | --- |
| `1K` | **$0.0336** | ≤ 10 | **$3.36** | 10 batches × 10 |
| `2K` | $0.0504 | ≤ 5 | $5.04 | 20 batches × 5 |
| `4K` | $0.1134 | ≤ 2 | $11.34 | 50 batches × 2 |

**Base list vs actual charge:**
- **Gemini Value (AI Studio / Vertex)** bills **per image delivered** at the official per-size price × your group multiplier/discount.
- **Gemini Official Direct (Enterprise)** bills **by token** (public catalog base rates: input `$1.5` / 1M tokens, output `$30` / 1M tokens).

That is why this runner prints **`usage.cost_usd` from the response body** on every successful batch and keeps a running `Decimal` total — not just an estimate. `usage.cost_usd` is the exact USD amount deducted from your balance for that request (when generation exceeds ~40s, HTTP headers are already sent as keep-alive, so the body `usage.cost_usd` is the reliable field to reconcile).

## Quickstart

Requires Python **3.8+** (standard library only).

Copy this folder (or clone the GitHub repository under `detongz` once published) and enter the folder containing `nb3_batch.py`:

```bash
cd nano-banana-3-batch-pack

export HOPBASE_API_KEY="sk-your-key"

# 1) Offline payload validation ($0, zero generation POSTs). If HOPBASE_API_KEY is set,
#    also runs the free $0 GET /v1/models group precheck — still zero paid POSTs.
python3 nb3_batch.py --prompt "A clean product photo of a sneaker on a white studio table" --total 100 --dry-run

# 2) $0 precheck only happens automatically before real runs; you can test it with --dry-run
#    or run a single 1K image batch to verify end-to-end output and usage.cost_usd.
python3 nb3_batch.py --prompt "A clean product photo of a sneaker on a white studio table" --total 1 --image-size 1K

# 3) Batch 100 1K images -> 10 batches of n=10, base list estimate $3.36.
#    Run --dry-run first, then drop --dry-run when ready to spend.
python3 nb3_batch.py --prompt "White studio sneaker, soft shadow, commercial product photography" --total 100 --image-size 1K --dry-run
python3 nb3_batch.py --prompt "White studio sneaker, soft shadow, commercial product photography" --total 100 --image-size 1K
```

### Reference images (image-to-image / SKU scene variations) — up to 14

Pass local file paths, `https://` URLs, or `data:` URLs. Repeat `--image` up to 14 times (mixing them is fine):

```bash
python3 nb3_batch.py \
  --prompt "Keep the exact sneaker design and logo placement from the reference; place it on a wet neon-lit street at night, cinematic reflection" \
  --image ./sku-front.png \
  --image ./sku-side.png \
  --image ./palette.png \
  --total 10 --image-size 1K --aspect-ratio 1:1
```

### Prove the 4 local 400 guards with `--dry-run`

Every command below exits with code `2` and sends **zero** generation POSTs (exit `0` only when clean):

```bash
python3 nb3_batch.py --prompt "shoe" --dry-run --payload-json '{"background":"transparent"}'
python3 nb3_batch.py --prompt "shoe" --dry-run --payload-json '{"mask":"mask.png"}'
python3 nb3_batch.py --prompt "shoe" --dry-run --payload-json '{"stream":true}'
python3 nb3_batch.py --prompt "shoe" --image-size 2K --n 6 --dry-run
python3 nb3_batch.py --prompt "shoe" --image-size 4K --n 3 --dry-run
```

## All-or-nothing batches and safe resume

Per HopBase's Gemini image documentation, images in a batch are generated in parallel and billed **all-or-nothing**: if any image in a batch fails, the whole batch fails and is not billed, and 400 parameter rejections are rejected before generation and not billed.

What the runner does so you never double-pay by accident:
1. **Validates every batch payload up front** before sending batch #1. A typo in payload #7 cannot blow up after you already paid for batches #1–#6.
2. **Runs a `$0 GET /v1/models` precheck by default** (skipped only with `--no-precheck`) to confirm `gemini-nano-banana-3` is in your key's groups. If it is missing, it exits with code `3` and sends **zero** POSTs.
3. **Stops immediately on a failed batch** (does not blindly burn through the remaining queue) and prints an explicit **all-or-nothing failure message**: which batch failed, server reason, how many images already succeeded, actual spend so far (`usage.cost_usd`), and the exact `--start-batch N` flag to resume from. On network timeouts, it tells you to check console **Usage** first before re-submitting that batch.
4. **Names output files by global batch index** (`nb3-b0001-01.png`, `nb3-b0002-01.png`, ...) and writes files only after every image in that batch decoded cleanly, so re-running a batch never leaves half a batch mixed into your folder.

Resume example (if batch 4 of 10 failed and batches 1–3 already saved 30 images):

```bash
# Same total/image-size/prompt so batch numbering matches:
python3 nb3_batch.py --prompt "White studio sneaker..." --total 100 --image-size 1K --start-batch 4
```

## CLI reference

| Flag | Default | Meaning |
| --- | --- | --- |
| `--prompt` / `--prompt-file` | — | Prompt text or path to a `.txt` prompt file |
| `--total` | `10` (or `--n` when `--n` set) | Total images desired across all batches |
| `-n, --n` | auto per tier cap | Explicit per-request `n`; rejected if above `1K≤10, 2K≤5, 4K≤2` |
| `--image-size` | `1K` | `1K`, `2K`, or `4K` (sent as top-level `image_size`) |
| `--aspect-ratio` | omitted (`1:1` model default) | One of the 10 official ratios (`16:9`, `9:16`, `3:4`, `4:3`, ...) |
| `--image` | — | Repeatable reference image (URL, Data URL, or local path; max 14) |
| `--payload-json` / `--payload-file` | — | Extra JSON object merged into payloads and validated by the same guards |
| `--base-url` | `https://api.hop-base.com/v1` (or `HOPBASE_BASE_URL`) | API base including `/v1` |
| `--api-key` | `HOPBASE_API_KEY` then `OPENAI_API_KEY` | Bearer key; never printed |
| `--model` | `gemini-nano-banana-3` | Model ID passed to precheck and POST |
| `--out-dir` | `./nb3_out` | Output directory for decoded images |
| `--timeout` | `300` | Read timeout in seconds per POST |
| `--start-batch` | `1` | 1-based batch number to resume from |
| `--no-precheck` | off | Skip the `$0 GET /v1/models` precheck |
| `--dry-run` | off | Validate payloads, print redacted plan, send **0 generation POSTs**, bill **$0** |

Exit codes: `0` success; `2` local payload/config validation rejection (would-be 400/413 blocked before network); `3` `$0` group precheck failed; `4` paid batch failed all-or-nothing (see `--start-batch` hint).

## Tests (offline, mocked HTTP, zero API spend)

```bash
python3 -m unittest discover
python3 -m py_compile nb3_batch.py tests/test_nb3_batch.py
```

All tests mock `http_request` and run offline: they verify all four guaranteed-400 interceptions, batch splitting caps, `$0` group precheck pass/fail, `--dry-run` zero POST / zero billing, all-or-nothing stop & `--start-batch` resume messaging, HTTP 200 keep-alive `error` bodies, 14-reference limit, local file Data URL encoding, `mime_type` extension choice, and stdlib-only imports.

## Links & references

- Public catalog / pricing JSON: https://api.hop-base.com/api/v1/models/pricing
- Images API reference (`POST /v1/images/generations`): https://hop-base.com/en/docs/api-reference/images-generations
- Gemini image guide (groups, reference limits, all-or-nothing rule): https://hop-base.com/en/docs/media/gemini-image
- List models (`GET /v1/models`, not billed): https://hop-base.com/en/docs/api-reference/models

## License

MIT — see [LICENSE](LICENSE).
