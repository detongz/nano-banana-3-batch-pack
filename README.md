# Nano Banana 3 Batch Pack (`gemini-nano-banana-3`)

Plan 100 product images at 1K as ten requests. If the fourth request times out, [check the original batch](#check-batch-4-before-retrying) before retrying. This Python 3.8+ client uses only the standard library and works with HopBase’s OpenAI-compatible Images API.

[Preview a single image or a batch offline](https://detongz.github.io/nano-banana-3-batch-pack/#get-started) before deciding whether to pay for generation. The runner checks the payload and plans requests. It cannot verify image quality or your account balance offline.

## Check access before funding a batch

[Create a HopBase account](https://api.hop-base.com/login?tab=register&inv=d8cb8ays&utm_source=github&utm_medium=readme&utm_campaign=nb3_batch_400_params). On Create account, enter your email and the six-digit verification code. Review the terms and check the box if you agree, then select Next. I may earn a referral commission at no extra cost to you.

[Backup registration link](https://api.hop-base.com/login?tab=register&inv=d8cb8ays) keeps the same invite code without campaign tags. You can also [visit HopBase without a referral](https://hop-base.com/).

Use a dedicated Gemini image key. In the [quickstart](#quickstart), check that `gemini-nano-banana-3` is available to the key before checking the group rate or topping up.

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

Public base list prices from `https://api.hop-base.com/api/v1/models/pricing` (verified 2026-12-26, HTTP 200 JSON):

| `image_size` | Base list price per image | Per-request `n` cap | 100 images (base list) | Auto-split batches for 100 |
| --- | --- | --- | --- | --- |
| `1K` | **$0.0336** | ≤ 10 | **$3.36** | 10 batches × 10 |
| `2K` | $0.0504 | ≤ 5 | $5.04 | 20 batches × 5 |
| `4K` | $0.1134 | ≤ 2 | $11.34 | 50 batches × 2 |

**Base list vs actual charge:**
- **Gemini Value (AI Studio / Vertex)** bills **per image delivered** at the official per-size price × your group multiplier/discount.
- **Gemini Official Direct (Enterprise)** bills **by token** (public catalog base rates: input `$1.5` / 1M tokens, output `$30` / 1M tokens).

The runner reads `usage.cost_usd` for each completed batch. If a charge is missing or invalid, `spent_usd` is `None`. Use `reported_subtotal_usd` for known amounts and reconcile `unverified_batches` in Usage. A reported zero is a known value.

## Quickstart

Download the [script](https://detongz.github.io/nano-banana-3-batch-pack/nb3_batch.py) and open its folder in a terminal with Python 3.8+. The sample generation commands below make **zero HTTP requests**, even if a key is already set.

### 1. Preview one image offline

```bash
python3 nb3_batch.py --dry-run --no-precheck \
  --prompt "White studio sneaker" \
  --image-size 1K --total 1
```

### 2. Check access and the first charge separately

- To check access, set `HOPBASE_API_KEY` privately and verify that the base URL is `https://api.hop-base.com/v1`. The client can fall back to `OPENAI_API_KEY`. Use only a dedicated HopBase key. Remove **only** `--no-precheck` from step 1, keeping `--dry-run`. This runs an unbilled model lookup. Look for `Precheck OK`. A skipped check does not verify access. Exit 3 means the check failed. Resolve key access before adding funds.
- **Paid, optional.** Review your group rate and balance first. To request one image, remove both preview flags from step 1 and keep `--total 1`. Use a fresh output folder for each new run. Compare `usage.cost_usd` with the matching Usage entry before scaling up. If the response is unclear, stop and check the original request.

### 3. Plan 100 images offline

```bash
python3 nb3_batch.py --dry-run --no-precheck \
  --prompt "White studio sneaker" \
  --image-size 1K --total 100
```

Ten batches of ten at 1K. The full plan is separate from any earlier single image. If that image counts toward your 100, set `--total 99` and use another output folder.

### Preview two local product references

Use your own files. The preview reads them locally. Repeat `--image` for up to 14 references.

```bash
python3 nb3_batch.py --dry-run --no-precheck \
  --prompt "Shoe on a wet street" \
  --image ./sku-front.png --image ./sku-side.png \
  --total 10 --image-size 1K --aspect-ratio 1:1
```

### Prove the 4 local 400 guards with `--dry-run`

Every command below exits with code `2` and sends **zero** generation POSTs (exit `0` only when clean):

```bash
python3 nb3_batch.py --prompt "shoe" --dry-run --no-precheck --payload-json '{"background":"transparent"}'
python3 nb3_batch.py --prompt "shoe" --dry-run --no-precheck --payload-json '{"mask":"mask.png"}'
python3 nb3_batch.py --prompt "shoe" --dry-run --no-precheck --payload-json '{"stream":true}'
python3 nb3_batch.py --prompt "shoe" --image-size 2K --n 6 --dry-run --no-precheck
python3 nb3_batch.py --prompt "shoe" --image-size 4K --n 3 --dry-run --no-precheck
```

## Check batch 4 before retrying

A timeout, partial download or incomplete response can occur after generation. Check Usage and the output folder first. A nonzero charge or an unresolved result is a reason to stop. The CLI does not deduplicate requests across runs.

If the first 3 of 10 batches were saved, preview the remaining plan using the original parameters. The example below selects batches 4–10, **70 images**. On a per-image group, at a multiplier of 1, that is a base estimate of `70 × $0.0336 = $2.352`. Token billing follows a different calculation.

```bash
python3 nb3_batch.py --dry-run --no-precheck \
  --prompt "White studio sneaker" \
  --image-size 1K --total 100 --start-batch 4
```

`--start-batch 4` includes batch 4. Without `--dry-run`, this sends new generation requests. Keep the original total and batch size. Only resume from a batch confirmed unprocessed. If batch 4 already completed, recover that result before considering batch 5.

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
| `--start-batch` | `1` | First selected batch, inclusive. Keep the original total |
| `--no-precheck` | off | Skip the `$0 GET /v1/models` precheck |
| `--dry-run` | off | Validate payloads, print redacted plan, send **0 generation POSTs**, bill **$0** |

Exit codes: `0` success; `2` local payload/config validation rejection (would-be 400/413 blocked before network); `3` `$0` group precheck failed; `4` batch stopped, verify Usage (see `--start-batch` hint).

## Tests (offline, mocked HTTP, zero API spend)

Run from the repository root with the full project downloaded.

```bash
python3 -m unittest discover
python3 -m py_compile nb3_batch.py tests/test_nb3_batch.py
```

The tests run offline with mocked HTTP. They cover copyable examples with a key already set, pending charges, all four guaranteed-400 interceptions, batch splitting caps, `$0` group precheck pass/fail, `--dry-run` zero POST / zero billing, all-or-nothing stop & `--start-batch` resume messaging, HTTP 200 keep-alive `error` bodies, 14-reference limit, local file Data URL encoding, `mime_type` extension choice, and stdlib-only imports.

## Links & references

- Public catalog / pricing JSON: https://api.hop-base.com/api/v1/models/pricing
- Images API reference (`POST /v1/images/generations`): https://hop-base.com/en/docs/api-reference/images-generations
- Gemini image guide (groups, reference limits, all-or-nothing rule): https://hop-base.com/en/docs/media/gemini-image
- List models (`GET /v1/models`, not billed): https://hop-base.com/en/docs/api-reference/models

## License

MIT — see [LICENSE](LICENSE).
