#!/usr/bin/env python3
"""Batch Nano Banana 3 (gemini-nano-banana-3) runner using Python stdlib only.

Endpoints used:
  - GET  {base_url}/models                 ($0 group precheck; never billed)
  - POST {base_url}/images/generations     (all generation + reference edits)
"""

import argparse
import base64
import binascii
import json
import mimetypes
import os
import socket
import ssl
import sys
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

DEFAULT_BASE_URL = "https://api.hop-base.com/v1"
DEFAULT_MODEL = "gemini-nano-banana-3"
MAX_N_BY_TIER = {"1K": 10, "2K": 5, "4K": 2}
MAX_REFERENCES = 14
MAX_BODY_BYTES = 60 * 1024 * 1024
ALLOWED_ASPECT_RATIOS = (
    "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9",
)
BASE_LIST_USD_PER_IMAGE = {"1K": Decimal("0.0336"), "2K": Decimal("0.0504"), "4K": Decimal("0.1134")}
ALLOWED_INPUT_KEYS = {
    "model", "prompt", "n", "image_size", "aspect_ratio",
    "images", "image", "background", "stream", "mask", "google",
}
MIME_TO_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
EXT_TO_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}


class NB3Error(Exception):
    pass


class NB3ConfigError(NB3Error):
    pass


class PayloadValidationError(NB3Error):
    pass


class GroupPrecheckError(NB3Error):
    pass


class NB3NetworkError(NB3Error):
    pass


class AllOrNothingBatchError(NB3Error):
    pass


def build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    cafile = paths.cafile or getattr(paths, "openssl_cafile", None)
    if cafile and os.path.exists(cafile):
        return ctx
    candidates = [
        "/etc/ssl/cert.pem",
        "/private/etc/ssl/cert.pem",
        "/usr/local/etc/openssl/cert.pem",
        "/usr/local/etc/openssl@3/cert.pem",
        "/opt/homebrew/etc/openssl@3/cert.pem",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return ssl.create_default_context(cafile=candidate)
    return ctx


def http_request(
    method: str,
    url: str,
    api_key: str,
    body: Optional[bytes] = None,
    timeout: float = 300.0,
    extra_headers: Optional[Mapping[str, str]] = None,
) -> Tuple[int, Dict[str, str], Any]:
    headers = {
        "Authorization": "Bearer " + api_key,
        "Accept": "application/json",
        "User-Agent": "nb3-batch-pack/1.0 (stdlib)",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)

    req = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
            raw = resp.read()
            status = getattr(resp, "status", None) or resp.getcode()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        hint = ""
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason).upper():
            hint = " (TLS certificate verification failed; check your Python CA certificates — never disable TLS verification)"
        raise NB3NetworkError("Network error calling %s: %s%s" % (url, reason, hint))
    except (socket.timeout, TimeoutError) as exc:
        raise NB3NetworkError(
            "Read timeout after %.0fs calling %s. A batch may still be finishing or may fail all-or-nothing; "
            "check console Usage before resubmitting this batch to avoid paying twice: %s" % (timeout, url, exc)
        )

    text = raw.decode("utf-8", errors="replace").strip()
    parsed = None
    if text:
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = {"_non_json_body": text[:2000]}
    return status, resp_headers, parsed


def format_error_detail(body: Any) -> str:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or json.dumps(err, ensure_ascii=False)
            code = err.get("code")
            return ("%s: " % code + str(msg)) if code else str(msg)
        if err is not None:
            return str(err)
        if body.get("message"):
            return str(body["message"])
        if body.get("_non_json_body"):
            return str(body["_non_json_body"])
    return json.dumps(body, ensure_ascii=False)[:1000] if body is not None else "(empty response body)"


def _extract_image_config(payload: Mapping[str, Any]) -> Tuple[Optional[Any], Optional[Any]]:
    google = payload.get("google")
    if isinstance(google, dict) and isinstance(google.get("image_config"), dict):
        cfg = google["image_config"]
        return cfg.get("image_size"), cfg.get("aspect_ratio")
    return None, None


def reference_to_data_or_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PayloadValidationError("Each reference image in images must be a non-empty URL, Data URL, or local file path.")
    s = value.strip()
    if s.startswith("https://") or s.startswith("http://"):
        return s
    if s.startswith("data:"):
        if not s.startswith("data:image/") or ";base64," not in s[:80]:
            raise PayloadValidationError("Reference Data URLs must look like data:image/png;base64,... (got: %s...)." % s[:24])
        return s
    path = os.path.abspath(os.path.expanduser(s))
    if not os.path.isfile(path):
        raise PayloadValidationError(
            "Reference image %r is not an http(s) URL, data:image URL, or an existing local file." % value
        )
    with open(path, "rb") as fh:
        raw = fh.read()
    ext = os.path.splitext(path)[1].lower()
    mime = EXT_TO_MIME.get(ext) or mimetypes.guess_type(path)[0] or _sniff_mime(raw) or "image/png"
    b64 = base64.b64encode(raw).decode("ascii")
    return "data:%s;base64,%s" % (mime, b64)


def _sniff_mime(raw: bytes) -> Optional[str]:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def normalize_reference_images(payload: Mapping[str, Any]) -> List[str]:
    images_val = payload.get("images")
    if images_val is None:
        images_val = payload.get("image")
    if images_val is None:
        return []
    items = [images_val] if isinstance(images_val, str) else list(images_val) if isinstance(images_val, Sequence) else None
    if items is None:
        raise PayloadValidationError("images must be a string or an array of strings.")
    if len(items) == 0:
        return []
    if len(items) > MAX_REFERENCES:
        raise PayloadValidationError(
            "Would return HTTP 400 (too many reference images: at most %d are supported for %s, got %d). "
            "Split your reference set or trim to <=14 images." % (MAX_REFERENCES, DEFAULT_MODEL, len(items))
        )
    return [reference_to_data_or_url(item) for item in items]


def validate_payload(payload: Mapping[str, Any], default_model: str = DEFAULT_MODEL) -> Dict[str, Any]:
    """Validate and normalize one /v1/images/generations JSON payload before any paid POST."""
    if not isinstance(payload, Mapping):
        raise PayloadValidationError("Payload must be a JSON object (dict).")

    if "mask" in payload:
        raise PayloadValidationError(
            'Would return HTTP 400: "mask" is not supported on Gemini image models. '
            'Remove the "mask" key entirely and describe the region to change in "prompt".'
        )

    bg = payload.get("background")
    if isinstance(bg, str) and bg.strip().lower() == "transparent":
        raise PayloadValidationError(
            'Would return HTTP 400: background="transparent" is not supported (Gemini image models cannot output '
            'transparent images). Remove "background" and use an opaque solid background prompt instead.'
        )

    if payload.get("stream"):
        raise PayloadValidationError(
            'Would return HTTP 400: stream=true is not supported on gemini-nano-banana-3 '
            '("Gemini image generation does not support stream=true"). Omit "stream" or pass false.'
        )

    unknown = set(payload.keys()) - ALLOWED_INPUT_KEYS
    if unknown:
        raise PayloadValidationError(
            "Unsupported field(s) for gemini-nano-banana-3 batch runner: %s. Use image_size (1K/2K/4K) and prompt/images."
            % ", ".join(sorted(repr(k) for k in unknown))
        )

    cfg_size, cfg_ratio = _extract_image_config(payload)
    image_size = payload.get("image_size", cfg_size if cfg_size is not None else "1K")
    if not isinstance(image_size, str) or image_size.upper() not in MAX_N_BY_TIER:
        raise PayloadValidationError(
            "image_size must be one of 1K, 2K, 4K (got %r)." % (image_size,)
        )
    image_size = image_size.upper()

    n = payload.get("n", 1)
    if isinstance(n, bool) or not isinstance(n, int):
        raise PayloadValidationError("n must be an integer (got %r)." % (n,))
    cap = MAX_N_BY_TIER[image_size]
    if n < 1 or n > 10:
        raise PayloadValidationError(
            "Would return HTTP 400: n must be between 1 and 10 (got n=%d)." % n
        )
    if n > cap:
        raise PayloadValidationError(
            "Would return HTTP 400: n=%d is too large for %s output (at most %d images per request at this size, "
            "response size limit). Lower n or use --total with automatic tier-sized batching "
            "(1K<=%d, 2K<=%d, 4K<=%d)." % (n, image_size, cap, MAX_N_BY_TIER["1K"], MAX_N_BY_TIER["2K"], MAX_N_BY_TIER["4K"])
        )

    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise PayloadValidationError('Would return HTTP 400: prompt must not be empty (provide non-empty "prompt").')

    aspect_ratio = payload.get("aspect_ratio", cfg_ratio)
    if aspect_ratio is not None and aspect_ratio not in ALLOWED_ASPECT_RATIOS:
        raise PayloadValidationError(
            'Would return HTTP 400: aspect_ratio %r is not supported; allowed values: %s'
            % (aspect_ratio, ", ".join(ALLOWED_ASPECT_RATIOS))
        )

    images = normalize_reference_images(payload)

    clean = {
        "model": str(payload.get("model") or default_model),
        "prompt": prompt.strip(),
        "n": n,
        "image_size": image_size,
    }
    if aspect_ratio is not None:
        clean["aspect_ratio"] = aspect_ratio
    if images:
        clean["images"] = images

    body_bytes = json.dumps(clean, ensure_ascii=False).encode("utf-8")
    if len(body_bytes) > MAX_BODY_BYTES:
        raise PayloadValidationError(
            "Serialized JSON body is %.2f MB, over the 60 MB gateway limit (HTTP 413 request_too_large). "
            "Compress or downscale reference images, or pass public https:// URLs instead of local Data URLs."
            % (len(body_bytes) / (1024.0 * 1024.0))
        )
    return clean


def plan_batches(total: int, image_size: str = "1K", batch_size: Optional[int] = None) -> List[int]:
    if isinstance(total, bool) or not isinstance(total, int) or total < 1:
        raise PayloadValidationError("--total must be a positive integer.")
    if image_size not in MAX_N_BY_TIER:
        raise PayloadValidationError("image_size must be one of 1K, 2K, 4K (got %r)." % image_size)
    cap = MAX_N_BY_TIER[image_size]
    step = cap if batch_size is None else batch_size
    if isinstance(step, bool) or not isinstance(step, int) or step < 1:
        raise PayloadValidationError("batch size (-n/--n) must be a positive integer.")
    sizes = []
    remaining = total
    while remaining > 0:
        take = min(step, remaining)
        sizes.append(take)
        remaining -= take
    return sizes


def build_payloads(
    prompt: str,
    total: int = 1,
    image_size: str = "1K",
    images: Optional[Sequence[str]] = None,
    aspect_ratio: Optional[str] = None,
    batch_size: Optional[int] = None,
    model: str = DEFAULT_MODEL,
    extra: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    sizes = plan_batches(total, image_size, batch_size)
    payloads = []
    for n in sizes:
        raw: Dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "n": n,
            "image_size": image_size,
        }
        if aspect_ratio is not None:
            raw["aspect_ratio"] = aspect_ratio
        if images:
            raw["images"] = list(images)
        if extra:
            for k, v in extra.items():
                if k in ("model",) and v is None:
                    continue
                raw[k] = v
        payloads.append(validate_payload(raw, default_model=model))
    return payloads


def preflight_models(
    base_url: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    timeout: float = 30.0,
) -> List[str]:
    url = base_url.rstrip("/") + "/models"
    status, _headers, body = http_request("GET", url, api_key, body=None, timeout=timeout)
    if status != 200:
        raise GroupPrecheckError(
            "$0 GET %s precheck failed with HTTP %d: %s" % (url, status, format_error_detail(body))
        )
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise GroupPrecheckError("Unexpected GET /v1/models response (missing data array).")
    ids = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            ids.append(item["id"])
        elif isinstance(item, str):
            ids.append(item)
    if model not in ids:
        raise GroupPrecheckError(
            "$0 GET /v1/models precheck: %r is NOT in this API key's groups (%d models visible). "
            "Create or edit a key that includes a Gemini image group (e.g. Gemini Value (AI Studio) or "
            "Gemini Official Direct (Enterprise)), then re-run. Zero POST requests were sent." % (model, len(ids))
        )
    return ids


def _ext_for_item(item: Mapping[str, Any], raw: bytes) -> str:
    mime = str(item.get("mime_type") or "").lower().split(";")[0].strip()
    if mime in MIME_TO_EXT:
        return MIME_TO_EXT[mime]
    sniffed = _sniff_mime(raw)
    if sniffed and sniffed in MIME_TO_EXT:
        return MIME_TO_EXT[sniffed]
    return "png"


def _redact_for_display(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _redact_for_display(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_for_display(v) for v in obj]
    if isinstance(obj, str) and obj.startswith("data:") and len(obj) > 80:
        return obj[:30] + "...<data URL, %d chars>" % len(obj)
    return obj


def _extract_cost_usd(body: Mapping[str, Any]) -> Optional[Decimal]:
    usage = body.get("usage")
    if isinstance(usage, dict) and usage.get("cost_usd") is not None:
        try:
            return Decimal(str(usage["cost_usd"]))
        except InvalidOperation:
            return None
    return None


def _fmt_usd(value: Optional[Decimal]) -> str:
    if value is None:
        return "n/a (field absent in response)"
    return "$" + format(value, ".8f")


def run_batches(
    payloads: Sequence[Mapping[str, Any]],
    base_url: str = DEFAULT_BASE_URL,
    api_key: str = "",
    out_dir: str = "./nb3_out",
    timeout: float = 300.0,
    dry_run: bool = False,
    precheck: bool = True,
    start_batch: int = 1,
    log: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Validate all payloads, optionally precheck ($0 GET), then POST each batch.

    Returns a summary dict. Raises PayloadValidationError before any network call if any
    batch violates the 4 guaranteed-400 rules, GroupPrecheckError if precheck fails, and
    AllOrNothingBatchError if a paid batch fails.
    """
    if start_batch < 1 or start_batch > max(1, len(payloads)):
        raise NB3ConfigError("start_batch %d is out of range for %d batches." % (start_batch, len(payloads)))
    validated = [validate_payload(p) for p in payloads]
    if not validated:
        raise NB3ConfigError("No batches to run.")

    image_size = validated[0]["image_size"]
    unit_price = BASE_LIST_USD_PER_IMAGE[image_size]
    planned_images = sum(p["n"] for p in validated)
    planned_est = unit_price * planned_images

    if dry_run:
        log("DRY RUN — validating payloads locally and sending ZERO paid POST requests.")
        if precheck and api_key:
            ids = preflight_models(base_url, api_key, validated[0]["model"], min(timeout, 30.0))
            log("Precheck OK ($0 GET /v1/models): model %s FOUND among %d visible models." % (validated[0]["model"], len(ids)))
        elif precheck and not api_key:
            log("Precheck skipped (no API key supplied). Set HOPBASE_API_KEY to also test the $0 GET /v1/models group check.")
        preview_batch = _redact_for_display(validated[start_batch - 1])
        log("First selected batch #%d payload preview: %s" % (start_batch, json.dumps(preview_batch, ensure_ascii=False)))
        log(
            "Plan: %d batch(es), %d image(s) at %s. Estimated base list cost = %d x %s = %s "
            "(actual charge follows your key group; check usage.cost_usd on billed runs)."
            % (len(validated), planned_images, image_size, planned_images, _fmt_usd(unit_price), _fmt_usd(planned_est))
        )
        log("Dry run result: 0 POST /v1/images/generations requests sent; billed usage.cost_usd = $0.00000000 ($0 charged).")
        return {
            "dry_run": True,
            "batches_planned": len(validated),
            "images_planned": planned_images,
            "estimated_base_list_usd": planned_est,
            "spent_usd": Decimal("0"),
            "post_calls": 0,
            "saved_files": [],
        }

    if not api_key:
        raise NB3ConfigError(
            "Missing API key. Set HOPBASE_API_KEY (or pass --api-key). Run --dry-run first with no key — it bills $0."
        )

    if precheck:
        ids = preflight_models(base_url, api_key, validated[0]["model"], min(timeout, 30.0))
        log("Precheck OK ($0 GET /v1/models): model %s FOUND among %d visible models." % (validated[0]["model"], len(ids)))

    total_cost = Decimal("0")
    done_images = 0
    saved_files: List[str] = []
    post_calls = 0
    generations_url = base_url.rstrip("/") + "/images/generations"
    total_batches = len(validated)

    for batch_num in range(start_batch, total_batches + 1):
        payload = validated[batch_num - 1]
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        post_calls += 1
        log(
            "Submitting batch %d/%d (POST /v1/images/generations, model=%s, n=%d, image_size=%s, refs=%d)..."
            % (batch_num, total_batches, payload["model"], payload["n"], image_size, len(payload.get("images", [])))
        )
        try:
            status, _resp_headers, resp_body = http_request(
                "POST", generations_url, api_key, body=body_bytes, timeout=timeout
            )
        except NB3NetworkError as exc:
            spent_now = _fmt_usd(total_cost)
            msg = (
                "\n=== BATCH %d/%d NETWORK FAILURE (all-or-nothing batch rule) ===\n"
                "Error: %s\n"
                "All-or-nothing: within one request, if any image fails the whole batch fails and is not billed; "
                "however, a client timeout can happen after the server finished. Check your console Usage before "
                "re-sending this batch.\n"
                "Already completed in this run: batches %d..%d (%d images saved, %s in usage.cost_usd — do NOT re-run those).\n"
                "Resume command: add --start-batch %d (and lower --total if needed so remaining batches line up).\n"
                % (
                    batch_num, total_batches, exc, start_batch, batch_num - 1, done_images, spent_now, batch_num,
                )
            )
            raise AllOrNothingBatchError(msg)

        items = resp_body.get("data") if isinstance(resp_body, dict) else None
        has_error_field = isinstance(resp_body, dict) and resp_body.get("error") is not None
        items_ok = (
            isinstance(items, list)
            and len(items) == payload["n"]
            and all(isinstance(it, dict) and not it.get("error") and it.get("b64_json") for it in items)
        )
        if status != 200 or has_error_field or not items_ok:
            reason = format_error_detail(resp_body)
            if status == 200 and (has_error_field or not items_ok):
                reason = "HTTP 200 keep-alive response did NOT contain %d valid images (treating as failed batch): %s" % (
                    payload["n"], reason
                )
            failed_cost = _extract_cost_usd(resp_body) if isinstance(resp_body, dict) else None
            cost_note = (
                "Response reported usage.cost_usd = %s." % _fmt_usd(failed_cost)
                if failed_cost is not None
                else "Per all-or-nothing + pre-generation 400 rules, this failed batch is not billed (no usage.cost_usd charge reported)."
            )
            msg = (
                "\n=== BATCH %d/%d FAILED (all-or-nothing) ===\n"
                "HTTP status: %d\n"
                "Server reason: %s\n"
                "All-or-nothing rule: within a batch, if any image fails the whole batch fails and is not billed; "
                "400 parameter rejections happen before generation and are not billed. %s\n"
                "Completed before failure: batches %d..%d succeeded -> %d image(s) saved in %s, charged so far %s "
                "(sum of usage.cost_usd). Batches %d..%d were NOT run.\n"
                "How to resume WITHOUT paying for finished batches again: fix the cause (or rephrase the prompt if "
                "400/502 model refusal), check console Usage, then re-run with --start-batch %d.\n"
                % (
                    batch_num, total_batches, status, reason, cost_note,
                    start_batch, batch_num - 1, done_images, out_dir, _fmt_usd(total_cost),
                    batch_num, total_batches, batch_num,
                )
            )
            raise AllOrNothingBatchError(msg)

        decoded: List[Tuple[str, bytes]] = []
        for idx, item in enumerate(items, start=1):
            try:
                raw_img = base64.b64decode(item["b64_json"], validate=True)
            except (binascii.Error, ValueError) as exc:
                raise AllOrNothingBatchError(
                    "Batch %d/%d returned invalid base64 in data[%d] (%s); nothing from this batch was written. "
                    "Check Usage before deciding whether to resume with --start-batch %d."
                    % (batch_num, total_batches, idx - 1, exc, batch_num)
                )
            ext = _ext_for_item(item, raw_img)
            decoded.append((".%s" % ext, raw_img))

        os.makedirs(out_dir, exist_ok=True)
        batch_files = []
        for img_idx, (suffix, raw_img) in enumerate(decoded, start=1):
            fname = "nb3-b%04d-%02d%s" % (batch_num, img_idx, suffix)
            fpath = os.path.join(out_dir, fname)
            with open(fpath, "wb") as fh:
                fh.write(raw_img)
            batch_files.append(fpath)

        cost_usd = _extract_cost_usd(resp_body)
        if cost_usd is not None:
            total_cost += cost_usd
        done_images += len(batch_files)
        saved_files.extend(batch_files)
        log(
            "Batch %d/%d OK: saved %d image(s) to %s | usage.cost_usd = %s | cumulative usage.cost_usd = %s"
            % (batch_num, total_batches, len(batch_files), out_dir, _fmt_usd(cost_usd), _fmt_usd(total_cost))
        )

    log(
        "Done: %d batch(es) run from batch #%d, %d image(s) saved in %s. Total charged (sum of usage.cost_usd) = %s."
        % (total_batches - start_batch + 1, start_batch, done_images, out_dir, _fmt_usd(total_cost))
    )
    return {
        "dry_run": False,
        "images_saved": done_images,
        "spent_usd": total_cost,
        "post_calls": post_calls,
        "saved_files": saved_files,
    }


def load_prompt(args: argparse.Namespace) -> str:
    if args.prompt is not None:
        return args.prompt
    if args.prompt_file:
        with open(os.path.expanduser(args.prompt_file), "r", encoding="utf-8") as fh:
            return fh.read()
    if args.payload_json:
        return str(json.loads(args.payload_json).get("prompt", ""))
    if args.payload_file:
        with open(os.path.expanduser(args.payload_file), "r", encoding="utf-8") as fh:
            return str(json.load(fh).get("prompt", ""))
    return ""


def parse_extra_payload(args: argparse.Namespace) -> Dict[str, Any]:
    extra: Dict[str, Any] = {}
    if args.payload_file:
        with open(os.path.expanduser(args.payload_file), "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if not isinstance(obj, dict):
            raise PayloadValidationError("--payload-file must contain a JSON object.")
        extra.update(obj)
    if args.payload_json:
        obj = json.loads(args.payload_json)
        if not isinstance(obj, dict):
            raise PayloadValidationError("--payload-json must be a JSON object.")
        extra.update(obj)
    return extra


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Batch runner for Nano Banana 3 (gemini-nano-banana-3) on HopBase /v1/images/generations. Pure stdlib.",
        epilog="Always run --dry-run first to validate the 4 guaranteed-400 rules at $0 before any paid generation.",
    )
    parser.add_argument("--prompt", help="Image prompt (or use --prompt-file / --payload-json)")
    parser.add_argument("--prompt-file", help="Read prompt text from a file")
    parser.add_argument("--total", type=int, default=None, help="Total images to generate (default: n if --n set, else 10)")
    parser.add_argument("-n", "--n", dest="batch_size", type=int, default=None,
                        help="Per-request n override. Must stay <= tier cap (1K<=10, 2K<=5, 4K<=2); oversized n is blocked locally.")
    parser.add_argument("--image-size", default="1K", choices=["1K", "2K", "4K"], help="Resolution tier (default: 1K)")
    parser.add_argument("--aspect-ratio", default=None, choices=list(ALLOWED_ASPECT_RATIOS), help="Optional aspect ratio")
    parser.add_argument("--image", dest="images", action="append", default=None,
                        help="Reference image: https URL, data:image URL, or local file path. Repeat up to 14 times.")
    parser.add_argument("--payload-json", help="Extra JSON object merged into each request payload (great for testing 400 guards)")
    parser.add_argument("--payload-file", help="JSON file merged into each request payload")
    parser.add_argument("--base-url", default=os.environ.get("HOPBASE_BASE_URL", DEFAULT_BASE_URL),
                        help="API base URL including /v1 (default: %(default)s)")
    parser.add_argument("--api-key", default=os.environ.get("HOPBASE_API_KEY") or os.environ.get("OPENAI_API_KEY", ""),
                        help="API key (default: env HOPBASE_API_KEY, fallback OPENAI_API_KEY)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model ID (default: %(default)s)")
    parser.add_argument("--out-dir", default="./nb3_out", help="Directory for decoded images (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=300.0, help="Per-request read timeout in seconds (default: 300)")
    parser.add_argument("--start-batch", type=int, default=1, help="1-based batch index to start from (for resuming after a failure)")
    parser.add_argument("--no-precheck", action="store_true", help="Skip the $0 GET /v1/models group precheck")
    parser.add_argument("--dry-run", action="store_true", help="Validate payloads and print plan; send 0 generation POSTs and bill $0")
    return parser


def main(argv: Optional[Sequence[str]] = None, log: Callable[[str], None] = print) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        extra = parse_extra_payload(args)
        prompt = load_prompt(args)
        image_size = str(extra.get("image_size", args.image_size)).upper()
        if image_size not in MAX_N_BY_TIER:
            raise PayloadValidationError("image_size must be one of 1K, 2K, 4K (got %r)." % image_size)

        raw_list: List[Dict[str, Any]] = []
        if args.batch_size is not None:
            total = args.total if args.total is not None else args.batch_size
            sizes = plan_batches(total, image_size, args.batch_size)
            for n in sizes:
                item: Dict[str, Any] = {
                    "model": args.model,
                    "prompt": prompt,
                    "n": n,
                    "image_size": image_size,
                }
                if args.aspect_ratio:
                    item["aspect_ratio"] = args.aspect_ratio
                if args.images:
                    item["images"] = list(args.images)
                item.update(extra)
                raw_list.append(item)
        else:
            total = args.total if args.total is not None else 10
            raw_list = build_payloads(
                prompt=prompt,
                total=total,
                image_size=image_size,
                images=args.images,
                aspect_ratio=args.aspect_ratio,
                batch_size=None,
                model=args.model,
                extra=extra,
            )

        summary = run_batches(
            raw_list,
            base_url=args.base_url,
            api_key=args.api_key,
            out_dir=args.out_dir,
            timeout=args.timeout,
            dry_run=args.dry_run,
            precheck=not args.no_precheck,
            start_batch=args.start_batch,
            log=log,
        )
        return 0
    except PayloadValidationError as exc:
        sys.stderr.write("LOCAL 400-GUARD REJECTION (no generation POST sent, $0 billed):\n%s\n" % exc)
        return 2
    except GroupPrecheckError as exc:
        sys.stderr.write("GROUP PRECHECK FAILED ($0 billed, no generation POST sent):\n%s\n" % exc)
        return 3
    except NB3ConfigError as exc:
        sys.stderr.write("CONFIG ERROR:\n%s\n" % exc)
        return 2
    except AllOrNothingBatchError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 4
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
