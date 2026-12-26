import ast
import base64
import html
import http.client
import json
import os
import py_compile
import re
import shlex
import ssl
import sys
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import nb3_batch  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")
JPG_B64 = base64.b64encode(JPG_BYTES).decode("ascii")


def ok_models_body(include_nb3=True, extra_ids=()):
    ids = list(extra_ids)
    if include_nb3:
        ids.insert(0, "gemini-nano-banana-3")
    return {"object": "list", "data": [{"id": i, "object": "model"} for i in ids]}


def ok_gen_body(n=1, cost_usd=0.0336, mime="image/png"):
    b64 = JPG_B64 if mime == "image/jpeg" else PNG_B64
    return {
        "created": 1760000000,
        "data": [{"b64_json": b64, "mime_type": mime} for _ in range(n)],
        "usage": {"input_tokens": 20, "output_tokens": 100 * n, "total_tokens": 120 * n, "cost_usd": cost_usd},
    }


class FakeHttp:
    def __init__(self, get_routes=None, post_handler=None):
        self.calls = []
        self.get_routes = list(get_routes or [])
        self.post_handler = post_handler
        self.post_calls = []
        self.get_calls = []

    def __call__(self, method, url, api_key, body=None, timeout=300.0, extra_headers=None):
        parsed_body = json.loads(body.decode("utf-8")) if body else None
        record = {"method": method, "url": url, "api_key": api_key, "json": parsed_body, "timeout": timeout}
        self.calls.append(record)
        assert "/images/edits" not in url, "Must never call /v1/images/edits"
        assert "/chat/completions" not in url, "Must never call /v1/chat/completions"
        if method == "GET":
            assert url.endswith("/models"), "Unexpected GET endpoint: %s" % url
            self.get_calls.append(record)
            if not self.get_routes:
                raise AssertionError("Unexpected GET /models call")
            return self.get_routes.pop(0)
        if method == "POST":
            assert url.endswith("/images/generations"), "Unexpected POST endpoint: %s" % url
            self.post_calls.append(record)
            if self.post_handler is None:
                n = parsed_body.get("n", 1)
                return 200, {}, ok_gen_body(n=n, cost_usd=round(n * 0.0336, 8))
            return self.post_handler(len(self.post_calls), parsed_body)
        raise AssertionError("Unexpected HTTP method: %s" % method)


class Nb3BatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out_dir = os.path.join(self.tmp.name, "out")
        env_patch = mock.patch.dict(os.environ, {"HOPBASE_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def run_cli(self, argv, fake_http=None):
        fake_http = fake_http or FakeHttp()
        logs = []
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake_http), \
                mock.patch("sys.stderr", new_callable=mock.MagicMock()) as err:
            rc = nb3_batch.main(argv, log=logs.append)
            err_text = "".join(call.args[0] for call in err.write.call_args_list)
        return rc, "\n".join(logs) + ("\n" + err_text if err_text else ""), fake_http


class TestFour400Guards(Nb3BatchTestCase):
    def test_background_transparent_blocked_direct_and_cli(self):
        with self.assertRaises(nb3_batch.PayloadValidationError) as ctx:
            nb3_batch.validate_payload({"prompt": "shoe", "background": "transparent"})
        self.assertIn("400", str(ctx.exception))
        self.assertIn("transparent", str(ctx.exception))

        rc, _out, fake = self.run_cli([
            "--prompt", "shoe", "--dry-run",
            "--payload-json", '{"background": "transparent"}',
        ])
        self.assertEqual(rc, 2)
        self.assertEqual(len(fake.calls), 0, "No HTTP calls of any kind on local 400-guard rejection")

    def test_mask_blocked_including_null_and_cli(self):
        for bad_mask in ("data:image/png;base64,AAAA", "mask.png", None):
            with self.assertRaises(nb3_batch.PayloadValidationError) as ctx:
                nb3_batch.validate_payload({"prompt": "shoe", "mask": bad_mask})
            self.assertIn("400", str(ctx.exception))
            self.assertIn("mask", str(ctx.exception))
            self.assertIn("prompt", str(ctx.exception))

        rc, _out, fake = self.run_cli([
            "--prompt", "shoe", "--dry-run",
            "--payload-json", json.dumps({"mask": "mask.png"}),
        ])
        self.assertEqual(rc, 2)
        self.assertEqual(len(fake.calls), 0)

    def test_stream_true_blocked_and_stream_false_stripped(self):
        with self.assertRaises(nb3_batch.PayloadValidationError) as ctx:
            nb3_batch.validate_payload({"prompt": "shoe", "stream": True})
        self.assertIn("400", str(ctx.exception))
        self.assertIn("stream", str(ctx.exception))

        clean = nb3_batch.validate_payload({"prompt": "shoe", "stream": False})
        self.assertNotIn("stream", clean)

        rc, _out, fake = self.run_cli([
            "--prompt", "shoe", "--dry-run",
            "--payload-json", '{"stream": true}',
        ])
        self.assertEqual(rc, 2)
        self.assertEqual(len(fake.calls), 0)

    def test_n_over_tier_caps_blocked_and_boundaries_allowed(self):
        cases = [("1K", 11, 10), ("2K", 6, 5), ("4K", 3, 2)]
        for tier, bad_n, ok_n in cases:
            with self.subTest(tier=tier, bad_n=bad_n):
                with self.assertRaises(nb3_batch.PayloadValidationError) as ctx:
                    nb3_batch.validate_payload({"prompt": "shoe", "image_size": tier, "n": bad_n})
                self.assertIn("400", str(ctx.exception))
                self.assertIn(str(ok_n), str(ctx.exception))

                rc, _out, fake = self.run_cli([
                    "--prompt", "shoe", "--image-size", tier, "--n", str(bad_n), "--dry-run",
                ])
                self.assertEqual(rc, 2)
                self.assertEqual(len(fake.calls), 0)

                clean = nb3_batch.validate_payload({"prompt": "shoe", "image_size": tier, "n": ok_n})
                self.assertEqual(clean["n"], ok_n)

                rc_ok, out_ok, _ = self.run_cli([
                    "--prompt", "shoe", "--image-size", tier, "--n", str(ok_n), "--dry-run",
                ])
                self.assertEqual(rc_ok, 0)
                self.assertIn("$0.00000000", out_ok)

        for bad_n in (0, -1, True, "3"):
            with self.assertRaises(nb3_batch.PayloadValidationError):
                nb3_batch.validate_payload({"prompt": "shoe", "n": bad_n})

    def test_all_four_guards_block_before_precheck_with_api_key(self):
        bad_payloads = [
            {"background": "transparent"},
            {"mask": "abc"},
            {"stream": True},
            {"image_size": "2K", "n": 6},
        ]
        for extra in bad_payloads:
            fake = FakeHttp(get_routes=[(200, {}, ok_models_body(True))])
            rc, _out, used = self.run_cli([
                "--prompt", "shoe", "--dry-run", "--api-key", "sk-test",
                "--payload-json", json.dumps(extra),
            ], fake)
            self.assertEqual(rc, 2)
            self.assertEqual(used.calls, [], "Must fail locally before even $0 GET precheck: %r" % extra)

    def test_plan_batches_splits_by_tier_and_rejects_explicit_oversize(self):
        self.assertEqual(nb3_batch.plan_batches(100, "1K"), [10] * 10)
        self.assertEqual(nb3_batch.plan_batches(100, "2K"), [5] * 20)
        self.assertEqual(nb3_batch.plan_batches(100, "4K"), [2] * 50)
        self.assertEqual(nb3_batch.plan_batches(23, "1K"), [10, 10, 3])
        with self.assertRaises(nb3_batch.PayloadValidationError):
            nb3_batch.build_payloads("shoe", total=30, image_size="2K", batch_size=6)


class TestGroupPrecheck(Nb3BatchTestCase):
    def test_precheck_runs_first_and_passes_when_model_visible(self):
        fake = FakeHttp(get_routes=[(200, {}, ok_models_body(True, ["gpt-6-astra"]))])
        rc, out, used = self.run_cli([
            "--prompt", "ceramic mug on white table", "--total", "2", "--n", "2",
            "--api-key", "sk-test", "--out-dir", self.out_dir,
        ], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(used.get_calls), 1)
        self.assertEqual(len(used.post_calls), 1)
        self.assertEqual(used.calls[0]["method"], "GET")
        self.assertEqual(used.calls[1]["method"], "POST")
        self.assertIn("FOUND", out)
        self.assertIn("usage.cost_usd", out)

    def test_precheck_missing_model_blocks_every_post(self):
        fake = FakeHttp(get_routes=[(200, {}, ok_models_body(False, ["gpt-6-astra", "deepseek-v4.1-flash"]))])
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake):
            with self.assertRaises(nb3_batch.GroupPrecheckError) as ctx:
                nb3_batch.run_batches(
                    [{"model": "gemini-nano-banana-3", "prompt": "shoe", "n": 1, "image_size": "1K"}],
                    api_key="sk-test", out_dir=self.out_dir, log=lambda _s: None,
                )
        self.assertIn("$0", str(ctx.exception))
        self.assertIn("gemini-nano-banana-3", str(ctx.exception))
        self.assertEqual(len(fake.get_calls), 1)
        self.assertEqual(len(fake.post_calls), 0)

        fake2 = FakeHttp(get_routes=[(200, {}, ok_models_body(False))])
        rc, _out, used2 = self.run_cli([
            "--prompt", "shoe", "--api-key", "sk-test", "--out-dir", self.out_dir,
        ], fake2)
        self.assertEqual(rc, 3)
        self.assertEqual(len(used2.post_calls), 0)

    def test_precheck_401_invalid_key_blocks_posts(self):
        fake = FakeHttp(get_routes=[(401, {}, {"error": {"message": "Invalid API key"}})])
        rc, _out, used = self.run_cli([
            "--prompt", "shoe", "--api-key", "sk-bad", "--out-dir", self.out_dir,
        ], fake)
        self.assertEqual(rc, 3)
        self.assertEqual(len(used.get_calls), 1)
        self.assertEqual(len(used.post_calls), 0)


class TestDryRunZeroBilling(Nb3BatchTestCase):
    def test_dry_run_100_images_estimates_3_36_and_sends_zero_post(self):
        fake = FakeHttp(get_routes=[(200, {}, ok_models_body(True))])
        rc, out, used = self.run_cli([
            "--prompt", "product scene", "--total", "100", "--image-size", "1K",
            "--dry-run", "--api-key", "sk-test", "--out-dir", self.out_dir,
        ], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(used.post_calls), 0, "dry-run must never send generation POST")
        self.assertLessEqual(len(used.get_calls), 1)
        self.assertIn("$3.36", out)
        self.assertIn("$0.00000000", out)
        self.assertFalse(os.path.exists(self.out_dir))

    def test_dry_run_without_key_sends_zero_http_at_all(self):
        fake = FakeHttp()
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake) as m:
            summary = nb3_batch.run_batches(
                nb3_batch.build_payloads("shoe", total=25, image_size="2K"),
                api_key="", dry_run=True, out_dir=self.out_dir, log=lambda _s: None,
            )
        self.assertEqual(m.call_count, 0)
        self.assertEqual(summary["spent_usd"], Decimal("0"))
        self.assertEqual(summary["post_calls"], 0)
        self.assertEqual(summary["batches_planned"], 5)
        self.assertEqual(summary["estimated_base_list_usd"], Decimal("1.2600"))


class TestAllOrNothingAndBillingOutput(Nb3BatchTestCase):
    def test_offline_resume_counts_only_remaining_images(self):
        with mock.patch.object(nb3_batch, "http_request") as http_mock:
            plan = nb3_batch.run_batches(
                nb3_batch.build_payloads("shoe", total=100), api_key="unused", dry_run=True,
                precheck=False, start_batch=4, log=lambda s: None)
            http_mock.assert_not_called()
        self.assertEqual((plan["batches_planned"], plan["images_planned"]), (7, 70))
        self.assertEqual(plan["estimated_base_list_usd"], Decimal("2.3520"))

    def test_missing_or_invalid_cost_is_not_a_zero_charge(self):
        for value in (None, "NaN", "bogus", "-1", "Infinity"):
            with self.subTest(cost=value):
                first = ok_gen_body(cost_usd="0.15")
                last = ok_gen_body(cost_usd=value)
                if value is None:
                    del last["usage"]["cost_usd"]
                lines = []
                with mock.patch.object(nb3_batch, "http_request",
                                       side_effect=[(200, {}, first), (200, {}, last)]):
                    result = nb3_batch.run_batches(
                        nb3_batch.build_payloads("shoe", total=2, batch_size=1),
                        api_key="test", precheck=False, out_dir=self.out_dir, log=lines.append)
                self.assertIsNone(result["spent_usd"])
                self.assertEqual(result["reported_subtotal_usd"], Decimal("0.15"))
                self.assertEqual(result["unverified_batches"], [2])
                self.assertNotIn("Total charged", " ".join(lines))

    def test_explicit_zero_cost_is_known(self):
        with mock.patch.object(nb3_batch, "http_request", return_value=(200, {}, ok_gen_body(cost_usd=0))):
            result = nb3_batch.run_batches(nb3_batch.build_payloads("shoe", 1),
                                           api_key="test", precheck=False,
                                           out_dir=self.out_dir, log=lambda s: None)
        self.assertEqual(result["spent_usd"], Decimal("0"))
        self.assertEqual(result["unverified_batches"], [])

    def test_incomplete_read_does_not_retry(self):
        with mock.patch.object(nb3_batch, "http_request",
                               side_effect=http.client.IncompleteRead(b"partial")) as req:
            with self.assertRaisesRegex(nb3_batch.AllOrNothingBatchError, "pending verification"):
                nb3_batch.run_batches(nb3_batch.build_payloads("shoe", 20),
                                      api_key="test", precheck=False, log=lambda s: None)
            self.assertEqual(req.call_count, 1)

    def test_unconfirmed_batch_never_promises_zero_charge_or_retries(self):
        for status, body in [(429, {}), (503, None), (200, {"_non_json_body": "unavailable"}),
                             (200, {"data": [{}]})]:
            with self.subTest(status=status, body=body):
                with mock.patch.object(nb3_batch, "http_request", return_value=(status, {}, body)) as req:
                    with self.assertRaises(nb3_batch.AllOrNothingBatchError) as ctx:
                        nb3_batch.run_batches(nb3_batch.build_payloads("shoe", 2, batch_size=1),
                                              api_key="test", precheck=False, log=lambda s: None)
                self.assertEqual(req.call_count, 1)
                self.assertIn("pending verification", str(ctx.exception))
                self.assertNotIn("not billed", str(ctx.exception))

    def test_partial_200_preserves_reported_cost(self):
        with mock.patch.object(nb3_batch, "http_request",
                               return_value=(200, {}, ok_gen_body(n=1, cost_usd="0.2"))) as req:
            with self.assertRaises(nb3_batch.AllOrNothingBatchError) as ctx:
                nb3_batch.run_batches(nb3_batch.build_payloads("shoe", 20),
                                      api_key="test", precheck=False, log=lambda s: None)
            self.assertIn("$0.20000000", str(ctx.exception))
            self.assertIn("do not resubmit", str(ctx.exception))
            self.assertNotIn(PNG_B64, str(ctx.exception))
            self.assertEqual(req.call_count, 1)

    def test_failed_batch_stops_aborts_with_resume_hint_and_keeps_prior_outputs(self):
        def handler(call_no, body):
            if call_no == 1:
                return 200, {}, ok_gen_body(n=body["n"], cost_usd=0.336)
            return 502, {}, {"error": {"message": "upstream provider failed"}}

        fake = FakeHttp(get_routes=[(200, {}, ok_models_body(True))], post_handler=handler)
        logs = []
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake):
            with self.assertRaises(nb3_batch.AllOrNothingBatchError) as ctx:
                nb3_batch.run_batches(
                    nb3_batch.build_payloads("shoe", total=30, image_size="1K"),
                    api_key="sk-test", out_dir=self.out_dir, log=logs.append,
                )
        msg = str(ctx.exception)
        self.assertEqual(len(fake.post_calls), 2, "Batch 3 must NOT run after batch 2 fails")
        self.assertIn("2/3", msg)
        self.assertIn("all-or-nothing", msg.lower())
        self.assertIn("pending verification", msg.lower())
        self.assertNotIn("failed batch is not billed", msg.lower())
        self.assertIn("--start-batch 2", msg)
        self.assertIn("$0.33600000", msg)
        self.assertIn("usage.cost_usd", "\n".join(logs))

        files = sorted(os.listdir(self.out_dir))
        self.assertEqual(len(files), 10)
        self.assertTrue(all(f.startswith("nb3-b0001-") for f in files))
        self.assertTrue(all(f.endswith(".png") for f in files))

    def test_main_exit_code_4_and_stderr_on_batch_failure(self):
        fake = FakeHttp(
            get_routes=[(200, {}, ok_models_body(True))],
            post_handler=lambda _c, _b: (400, {}, {"error": {"message": "prompt must not be empty"}}),
        )
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake), \
                mock.patch("sys.stderr", new_callable=mock.MagicMock) as err:
            rc = nb3_batch.main([
                "--prompt", "shoe", "--total", "20", "--api-key", "sk-test",
                "--out-dir", self.out_dir,
            ], log=lambda _s: None)
        self.assertEqual(rc, 4)
        stderr_text = "".join(call.args[0] for call in err.write.call_args_list)
        self.assertIn("all-or-nothing", stderr_text.lower())
        self.assertIn("--start-batch 1", stderr_text)
        self.assertFalse(os.path.exists(self.out_dir))

    def test_http_200_keepalive_body_with_error_is_treated_as_failure(self):
        fake = FakeHttp(
            get_routes=[(200, {}, ok_models_body(True))],
            post_handler=lambda _c, _b: (200, {}, {"error": {"code": "safety_rejected", "message": "rejected"}}),
        )
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake):
            with self.assertRaises(nb3_batch.AllOrNothingBatchError) as ctx:
                nb3_batch.run_batches(
                    nb3_batch.build_payloads("shoe", total=1),
                    api_key="sk-test", out_dir=self.out_dir, precheck=False, log=lambda _s: None,
                )
        self.assertIn("HTTP 200", str(ctx.exception))
        self.assertFalse(os.path.exists(self.out_dir))

    def test_resume_from_failed_batch_does_not_rebill_completed_batches(self):
        state = {"fail_once": True}

        def handler(call_no, body):
            if call_no == 2 and state["fail_once"]:
                state["fail_once"] = False
                return 502, {}, {"error": "temporary"}
            n = body["n"]
            return 200, {}, ok_gen_body(n=n, cost_usd=float(Decimal("0.0336") * n))

        fake = FakeHttp(post_handler=handler)
        payloads = nb3_batch.build_payloads("shoe", total=30, image_size="1K")
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake):
            with self.assertRaises(nb3_batch.AllOrNothingBatchError):
                nb3_batch.run_batches(
                    payloads, api_key="sk-test", out_dir=self.out_dir, precheck=False, log=lambda _s: None
                )
            self.assertEqual(len(fake.post_calls), 2)

            logs2 = []
            summary = nb3_batch.run_batches(
                payloads, api_key="sk-test", out_dir=self.out_dir,
                precheck=False, start_batch=2, log=logs2.append,
            )
        self.assertEqual(len(fake.post_calls), 4)
        self.assertEqual(summary["post_calls"], 2)
        self.assertEqual(summary["images_saved"], 20)
        self.assertEqual(summary["spent_usd"], Decimal("0.672"))
        self.assertEqual(len(os.listdir(self.out_dir)), 30)
        self.assertIn("usage.cost_usd", "\n".join(logs2))

    def test_network_timeout_mentions_console_usage_check(self):
        def timeout_post(_method, url, _key, body=None, timeout=300.0, extra_headers=None):
            raise nb3_batch.NB3NetworkError("Read timeout after 300s")

        with mock.patch.object(nb3_batch, "http_request", side_effect=timeout_post):
            with self.assertRaises(nb3_batch.AllOrNothingBatchError) as ctx:
                nb3_batch.run_batches(
                    nb3_batch.build_payloads("shoe", total=1),
                    api_key="sk-test", out_dir=self.out_dir, precheck=False, log=lambda _s: None,
                )
        self.assertIn("Usage", str(ctx.exception))
        self.assertIn("--start-batch 1", str(ctx.exception))

    def test_mime_type_and_magic_bytes_pick_file_extension(self):
        bodies = [
            ok_gen_body(n=1, cost_usd=0.05, mime="image/jpeg"),
            {"data": [{"b64_json": JPG_B64}]},
        ]
        counter = {"i": 0}

        def post_handler(_call, _body):
            b = bodies[counter["i"]]
            counter["i"] += 1
            return 200, {}, b

        fake = FakeHttp(post_handler=post_handler)
        with mock.patch.object(nb3_batch, "http_request", side_effect=fake):
            summary = nb3_batch.run_batches(
                nb3_batch.build_payloads("shoe", total=2, batch_size=1),
                api_key="sk-test", out_dir=self.out_dir, precheck=False, log=lambda _s: None,
            )
        exts = sorted(os.path.splitext(os.path.basename(p))[1] for p in summary["saved_files"])
        self.assertEqual(exts, [".jpg", ".jpg"])
        for p in summary["saved_files"]:
            with open(p, "rb") as fh:
                self.assertEqual(fh.read(), JPG_BYTES)


class TestReferenceImagesAndPayloadLimits(Nb3BatchTestCase):
    def test_fourteen_references_accepted_fifteen_blocked(self):
        refs = ["https://example.com/ref-%d.png" % i for i in range(14)]
        payloads = nb3_batch.build_payloads("place shoe in scene", total=1, images=refs)
        self.assertEqual(len(payloads[0]["images"]), 14)

        fake = FakeHttp()
        rc, _out, used = self.run_cli([
            "--prompt", "x", "--dry-run",
            *[arg for r in refs + ["https://example.com/ref-14.png"] for arg in ("--image", r)],
        ], fake)
        self.assertEqual(rc, 2)
        self.assertEqual(used.calls, [])

    def test_local_file_reference_encoded_and_sent_to_generations_only(self):
        local_img = os.path.join(self.tmp.name, "sku.png")
        with open(local_img, "wb") as fh:
            fh.write(PNG_BYTES)
        fake = FakeHttp(get_routes=[(200, {}, ok_models_body(True))])
        rc, _out, used = self.run_cli([
            "--prompt", "Put this shoe on a beach rock", "--image", local_img,
            "--api-key", "sk-test", "--out-dir", self.out_dir,
        ], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(used.post_calls), 1)
        sent = used.post_calls[0]["json"]
        self.assertEqual(len(sent["images"]), 1)
        self.assertTrue(sent["images"][0].startswith("data:image/png;base64,"))
        decoded = base64.b64decode(sent["images"][0].split(",", 1)[1])
        self.assertEqual(decoded, PNG_BYTES)
        for forbidden in ("background", "mask", "stream", "size", "response_format", "output_format"):
            self.assertNotIn(forbidden, sent)

    def test_images_wins_over_image_and_invalid_ref_rejected(self):
        clean = nb3_batch.validate_payload({
            "prompt": "x",
            "images": ["https://example.com/a.png"],
            "image": "https://example.com/should-not-be-sent.png",
        })
        self.assertEqual(clean["images"], ["https://example.com/a.png"])
        self.assertNotIn("image", clean)
        with self.assertRaises(nb3_batch.PayloadValidationError):
            nb3_batch.validate_payload({"prompt": "x", "images": ["/no/such/file-xyz.png"]})

    def test_oversized_body_blocked_locally(self):
        local_img = os.path.join(self.tmp.name, "big.png")
        with open(local_img, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n" + b"0" * 4096)
        with mock.patch.object(nb3_batch, "MAX_BODY_BYTES", 1024):
            with self.assertRaises(nb3_batch.PayloadValidationError) as ctx:
                nb3_batch.validate_payload({"prompt": "x", "images": [local_img]})
        self.assertIn("413", str(ctx.exception))

    def test_empty_prompt_rejected(self):
        for p in ("", "   \n "):
            with self.assertRaises(nb3_batch.PayloadValidationError):
                nb3_batch.validate_payload({"prompt": p})


class TestStdlibAndSafetyGuarantees(Nb3BatchTestCase):
    def test_copyable_batch_examples_are_offline_even_with_a_key(self):
        for name in ("README.md", "index.html"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                source = html.unescape(fh.read()).replace("\\\n", " ")
            examples = re.findall(r"python3 nb3_batch[.]py [^\n<]+", source)
            self.assertTrue(examples, name)
            for example in examples:
                with self.subTest(document=name, example=example):
                    args = shlex.split(example)[2:]
                    self.assertIn("--dry-run", args)
                    self.assertIn("--no-precheck", args)
                    for i, arg in enumerate(args):
                        if arg == "--image":
                            path = os.path.join(self.tmp.name, os.path.basename(args[i + 1]))
                            with open(path, "wb") as fh:
                                fh.write(PNG_BYTES)
                            args[i + 1] = path
                    rc, _, fake = self.run_cli(args + ["--api-key", "offline-test"])
                    invalid = "--payload-json" in args or "--n" in args
                    self.assertEqual(rc, 2 if invalid else 0)
                    self.assertEqual(fake.calls, [])

    def test_py_compile_and_stdlib_only_imports(self):
        src_path = os.path.join(ROOT, "nb3_batch.py")
        pyc_path = os.path.join(self.tmp.name, "nb3_batch.pyc")
        py_compile.compile(src_path, cfile=pyc_path, doraise=True)
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        stdlib_names = {
            "argparse", "base64", "binascii", "json", "mimetypes", "os", "socket", "ssl",
            "sys", "urllib", "http", "decimal", "typing",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertTrue(top in stdlib_names, "Non-stdlib import: %s" % alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                self.assertIn(top, stdlib_names, "Non-stdlib import-from: %s" % node.module)

    def test_ssl_context_keeps_certificate_verification_enabled(self):
        ctx = nb3_batch.build_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


if __name__ == "__main__":
    unittest.main()
