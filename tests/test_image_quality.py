"""Independently authored synthetic fixtures; never contact an external upstream."""
import asyncio
import base64
import io
import json
import logging
import os
import struct
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
import warnings
import zlib
from unittest.mock import patch
from urllib.parse import quote

import httpcore
import httpx
from PIL import Image, PngImagePlugin
from pydantic import ValidationError

from features.image_quality import api, engine
from shared import network
from workbench import create_app


def synthetic_png(size=(16, 24), text="synthetic metadata"):
    output = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", text)
    Image.new("RGB", size, (21, 93, 80)).save(output, "PNG", pnginfo=info)
    return output.getvalue()


def payload(**overrides):
    return {"base_url": "https://synthetic.example/v1", "api_key": "synthetic-ephemeral-key",
            "prompt": "Synthetic fixture: three geometric shapes.", "confirm_live": True,
            "timeout_seconds": 2, **overrides}


def upstream_image(**overrides):
    return {"data": [{"b64_json": base64.b64encode(synthetic_png()).decode()}], **overrides}


def gemini_response(*parts, reason="STOP", **overrides):
    return {"candidates": [{"content": {"parts": list(parts)}, "finishReason": reason}], **overrides}


def inline_image(raw=None):
    return {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(raw or synthetic_png()).decode()}}


def synthetic_jpeg(size=(24, 16), *, orientation=6):
    output = io.BytesIO()
    exif = Image.Exif()
    exif[0x010E] = "synthetic-private-description"
    exif[0x0112] = orientation
    Image.new("RGB", size, (21, 93, 80)).save(output, "JPEG", exif=exif)
    return output.getvalue()


def png_chunks(raw):
    offset = 8
    while offset < len(raw):
        length = struct.unpack_from(">I", raw, offset)[0]
        yield raw[offset + 4:offset + 8], raw[offset + 8:offset + 8 + length]
        offset += length + 12


def make_png(chunks):
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        for kind, data in chunks)


class SettingsTests(unittest.TestCase):
    def test_endpoint_normalization(self):
        cases = {
            "https://synthetic.example": "https://synthetic.example/v1/images/generations",
            "https://synthetic.example/v1/": "https://synthetic.example/v1/images/generations",
            "https://synthetic.example/prefix/v1": "https://synthetic.example/prefix/v1/images/generations",
            "https://synthetic.example/v1/images/generations/": "https://synthetic.example/v1/images/generations",
        }
        for supplied, expected in cases.items():
            with self.subTest(kind=supplied.split("/")[-1]):
                self.assertEqual(engine.endpoint_url(supplied), expected)

    def test_rejects_invalid_or_sensitive_input(self):
        for override in [
            {"model": " "}, {"prompt": " \n"}, {"api_key": "bad\nkey"},
            {"protocol": "other"}, {"model": "a" * 161}, {"model": "a\nb"},
            {"decode_limits": {"max_megapixels": True}}, {"decode_limits": {"max_edge": 16385}},
            {"decode_limits": {"max_megapixels": 41}}, {"decode_limits": {"max_image_mib": 161}},
            {"decode_limits": {"max_image_mib": 0}}, {"decode_limits": {"other": 1}},
            {"model": "sk-synthetic-credential"}, {"model": "prefix/synthetic-ephemeral-key"},
            {"model": "https://example.test"}, {"url_mode": "guess"}, {"fetch_image_url": 1},
            {"base_url": "https://example.test/../new"}, {"base_url": "https://example.test/%2e%2e"},
            {"base_url": "https://example.test/{model}"}, {"base_url": "https://example.test\\bad"},
            {"base_url": "https://synthetic.example/?token=synthetic"},
            {"base_url": "file:///tmp/synthetic"}, {"base_url": "https://synthetic.example/#secret"},
            {"base_url": "https://" + "synthetic-user:synthetic-password@" + "example.test"},
            {"base_url": "https://synthetic.example:0"}, {"timeout_seconds": float("nan")},
            {"base_url": "http://[v1.synthetic]"},
            {"size": "unbounded"}, {"quality": "unknown"}, {"n": 9}, {"confirm_live": "yes"},
        ]:
            with self.subTest(field=next(iter(override))):
                with self.assertRaises(ValidationError):
                    engine.GenerationInput(**payload(**override))

    def test_native_routes_base_prefix_full_and_template(self):
        root = "https://synthetic.example"
        endpoint = "/models/synthetic-4.2:generateContent"
        for supplied, expected in [
            ("", "/v1beta" + endpoint), ("/", "/v1beta" + endpoint),
            ("/v1/", "/v1" + endpoint), ("/proxy/v2/models", "/proxy/v2" + endpoint),
            ("/v1beta" + endpoint + "/", "/v1beta" + endpoint),
            ("/edge/models/{model}:generateContent", "/edge" + endpoint),
        ]:
            settings = engine.Settings(protocol="gemini", base_url=root + supplied, model="models/synthetic-4.2")
            self.assertEqual(settings.endpoint, root + expected)
            self.assertEqual(settings.model, "synthetic-4.2")
        custom = engine.Settings(protocol="gemini", url_mode="exact", base_url=root + "/service/{model}/render/",
                                 model="future-7")
        self.assertEqual(custom.endpoint, root + "/service/future-7/render/")
        self.assertEqual(engine.Settings(base_url=root + "/edge/create/", url_mode="exact").endpoint,
                         root + "/edge/create/")
        self.assertEqual(engine.Settings(protocol="gemini", base_url=root).model, "gemini-3.1-flash-image")
        self.assertEqual(engine.Settings(model="relay/new-10:high", base_url=root).model, "relay/new-10:high")

    def test_protocol_mismatch_path_injection_and_mixed_parameters_are_rejected(self):
        for override in [
            {"model": "models/../bad"}, {"model": "models/"}, {"model": "id:generateContent"},
            {"model": "new%2fimage"}, {"model": "id?key=1"}, {"model": "id#fragment"},
            {"base_url": "https://synthetic.example/v1/models/unselected:generateContent"},
            {"base_url": "https://synthetic.example/v1/models/{model}:streamGenerateContent"},
            {"base_url": "https://synthetic.example/{model}/{model}"}, {"url_mode": "exact"},
            {"base_url": "https://synthetic.example/images/generations"},
            {"protocol": "openai-images", "base_url": "https://synthetic.example/models/id:generateContent"},
            {"size": "1024x1024"}, {"quality": "high"}, {"aspect_ratio": "99:1"}, {"image_size": "9K"},
            {"protocol": "openai-images", "aspect_ratio": "16:9"},
            {"protocol": "openai-images", "image_size": "4K"},
        ]:
            with self.subTest(field=next(iter(override))), self.assertRaises(ValidationError):
                engine.GenerationInput(**payload(**{"protocol": "gemini", **override}))

    def test_inspection_matches_protocol_and_selected_model(self):
        config = {"protocol": "gemini", "base_url": "https://synthetic.example/v1beta",
                  "aspect_ratio": "16:9", "image_size": "4K"}
        settings = engine.Settings(**config, model="new-image")
        result = engine.inspect_settings(settings)
        self.assertEqual(result["endpoint_fingerprint"], engine.fingerprint(settings.endpoint))
        self.assertNotEqual(result["endpoint_fingerprint"],
                            engine.inspect_settings(engine.Settings(**config, model="other"))["endpoint_fingerprint"])
        self.assertEqual((result["protocol"], result["model"], result["image_size"]), ("gemini", "new-image", "4K"))
        for private in ("synthetic.example", "output_format", "quality", '"size"'):
            self.assertNotIn(private, json.dumps(result))

    def test_large_actual_sizes_and_decode_limits(self):
        for size in [(3840, 2161), (5440, 3060), (5504, 3072), (6000, 4000), (11584, 1448)]:
            engine.check_dimensions(size)
        for size in [(12289, 10), (5000, 5001)]:
            with self.assertRaisesRegex(engine.InvalidImage, "image_size_limit"):
                engine.check_dimensions(size)
        with self.assertRaisesRegex(engine.InvalidImage, "image_size_limit"):
            engine.normalize_png(synthetic_jpeg(), "image/jpeg", engine.DecodeLimits(max_edge=20))
        engine.check_dimensions((7680, 4320), engine.DecodeLimits(max_megapixels=40))

    def test_overlapping_decodes_leave_process_warning_policy_untouched(self):
        first, second = synthetic_png(), synthetic_png((17, 23))
        entered, overlap, release = threading.Event(), threading.Event(), threading.Event()
        prepare = engine.prepare_png

        def interleave(raw):
            if raw == first:
                entered.set()
                self.assertTrue(overlap.wait(5))
            else:
                overlap.set()
                self.assertTrue(release.wait(5))
            return prepare(raw)

        with warnings.catch_warnings(), patch.object(engine, "prepare_png", interleave):
            before = list(warnings.filters)
            with ThreadPoolExecutor(max_workers=2) as pool:
                one = pool.submit(engine.normalize_png, first)
                try:
                    self.assertTrue(entered.wait(5))
                    during = list(warnings.filters)
                    two = pool.submit(engine.normalize_png, second)
                    self.assertEqual(one.result(5)[1:3], (16, 24))
                finally:
                    release.set()
                self.assertEqual(two.result(5)[1:3], (17, 23))
            self.assertEqual(warnings.filters, before)
            self.assertEqual(during, before)

    def test_decode_respects_stricter_pillow_limits_even_if_warnings_are_ignored(self):
        samples = [(synthetic_png(), "image/png"), (synthetic_jpeg(), "image/jpeg")]
        with warnings.catch_warnings(), patch.object(Image, "MAX_IMAGE_PIXELS", 300):
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            for raw, kind in samples:
                with self.subTest(kind=kind), self.assertRaisesRegex(engine.InvalidImage, "invalid_image"):
                    engine.normalize_png(raw, kind)

    def test_png_header_beyond_pixel_budget_is_rejected_before_pillow(self):
        chunks = list(png_chunks(synthetic_png()))
        chunks[0] = b"IHDR", struct.pack(">II", 11000, 11000) + chunks[0][1][8:]
        with patch.object(Image, "open", side_effect=AssertionError("unexpected decode")):
            with self.assertRaises(engine.ImageSizeLimit) as caught:
                engine.normalize_png(make_png(chunks))
        self.assertEqual((caught.exception.width, caught.exception.height, caught.exception.reason),
                         (11000, 11000, "max_megapixels"))

    def test_readonly_inspection_excludes_url_and_secrets(self):
        result = engine.inspect_settings(engine.Settings(base_url="https://synthetic.example/v1"))
        self.assertEqual(result["model"], "gpt-image-2")
        self.assertEqual(result["protocol"], "openai-images")
        self.assertEqual(len(result["endpoint_fingerprint"]), 64)
        self.assertNotIn("https://", json.dumps(result))

    def test_png_validation_preserves_pixels_and_strips_metadata(self):
        raw = synthetic_png(text="synthetic-ephemeral-key")
        clean, width, height, upstream_hash = engine.normalize_png(base64.b64encode(raw).decode())
        self.assertEqual((width, height), (16, 24))
        self.assertNotIn(b"synthetic-ephemeral-key", clean)
        with Image.open(io.BytesIO(clean)) as image:
            self.assertEqual(image.getpixel((0, 0)), (21, 93, 80, 255))
        self.assertEqual(len(upstream_hash), 64)

    def test_png_preserves_16_bit_greyscale_without_clamping(self):
        levels = [0, 257, 16384, 32768, 65535]
        original = Image.frombytes("I;16", (5, 1), struct.pack("<5H", *levels))
        output = io.BytesIO()
        original.save(output, "PNG")
        raw = output.getvalue()
        clean, *_ = engine.normalize_png(base64.b64encode(raw).decode())
        with Image.open(io.BytesIO(clean)) as image:
            self.assertEqual([image.getpixel((x, 0)) for x in range(5)], levels)

    def test_png_transparency_is_preserved_for_binary_and_16_bit_greyscale(self):
        for mode, pixels, transparent in [("1", [0, 255], 1), ("I;16", [257, 32768], 257)]:
            original = Image.new(mode, (2, 1))
            original.putdata(pixels)
            output = io.BytesIO()
            original.save(output, "PNG", transparency=transparent)
            clean, *_ = engine.normalize_png(base64.b64encode(output.getvalue()).decode())
            with Image.open(io.BytesIO(clean)) as image:
                if mode == "1":
                    self.assertEqual([image.getpixel((x, 0)) for x in range(2)], [(0, 0, 0, 255), (255, 255, 255, 0)])
                else:
                    self.assertEqual(image.info["transparency"], transparent)
                    self.assertEqual([image.getpixel((x, 0)) for x in range(2)], pixels)

    def test_png_preserves_palette_transparency_and_rendering_chunks(self):
        original = Image.new("P", (2, 1))
        marker = b"synthetic-unused-palette-metadata"
        original.putpalette(bytes([255, 0, 0, 0, 255, 0]) + marker + bytes(762 - len(marker)))
        original.putdata([0, 1])
        info = PngImagePlugin.PngInfo()
        info.add(b"gAMA", struct.pack(">I", 45455))
        info.add(b"sRGB", b"\0")
        info.add_text("Comment", "synthetic-private-metadata")
        output = io.BytesIO()
        original.save(output, "PNG", transparency=bytes([0, 128]), pnginfo=info)
        raw = output.getvalue()
        clean, *_ = engine.normalize_png(base64.b64encode(raw).decode())
        self.assertNotIn(b"synthetic-private-metadata", clean)
        self.assertNotIn(marker, clean)
        with Image.open(io.BytesIO(clean)) as image:
            self.assertEqual(image.info["gamma"], 0.45455)
            self.assertEqual(image.info["srgb"], 0)
            rgba = image.convert("RGBA")
            self.assertEqual([rgba.getpixel((x, 0)) for x in range(2)], [(255, 0, 0, 0), (0, 255, 0, 128)])

    def test_unpreservable_colour_profiles_and_animation_are_explicitly_rejected(self):
        for chunk in (b"iCCP", b"cICP", b"mDCV", b"cLLI", b"acTL", b"sBIT", b"bKGD"):
            raw = synthetic_png()
            data = b"synthetic-private-metadata"
            # Insert an actual wire-format chunk; Pillow's writer omits some chunk names.
            inserted = struct.pack(">I", len(data)) + chunk + data + struct.pack(">I", zlib.crc32(chunk + data))
            raw = raw[:33] + inserted + raw[33:]
            with self.assertRaisesRegex(engine.InvalidImage, "unsupported_png_features"):
                engine.normalize_png(base64.b64encode(raw).decode())

    def test_16_bit_rgb_is_rejected_instead_of_reduced_to_8_bits(self):
        raw = make_png([(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 16, 2, 0, 0, 0)),
                        (b"IDAT", zlib.compress(b"\0" + struct.pack(">3H", 0, 32768, 65535))),
                        (b"IEND", b"")])
        with self.assertRaisesRegex(engine.InvalidImage, "unsupported_png_features"):
            engine.normalize_png(base64.b64encode(raw).decode())

    def test_invalid_image_and_format_rejected(self):
        jpeg = io.BytesIO()
        Image.new("RGB", (2, 2)).save(jpeg, "JPEG")
        for encoded in ["not-base64%%", base64.b64encode(synthetic_png()[:-20]).decode(),
                        base64.b64encode(jpeg.getvalue()).decode()]:
            with self.assertRaises(engine.InvalidImage):
                engine.normalize_png(encoded)

    def test_usage_missing_values_and_boolean_not_reported_as_tokens(self):
        self.assertIsNone(engine.safe_usage(None))
        self.assertEqual(engine.safe_usage({"input_tokens": 0, "output_tokens": True, "total_tokens": -1,
                                          "unknown": "synthetic"}), {"input_tokens": 0})


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_jpeg_exif_is_private_in_the_decode_worker_for_both_protocols(self):
        logger = logging.getLogger("PIL.TiffImagePlugin")
        for protocol in ("openai-images", "gemini"):
            for orientation, size in ((1, (24, 16)), (6, (16, 24))):
                with self.subTest(protocol=protocol, orientation=orientation):
                    encoded = base64.b64encode(synthetic_jpeg(orientation=orientation)).decode()
                    if protocol == "gemini":
                        data = gemini_response({"inlineData": {"mimeType": "image/jpeg", "data": encoded}})
                    else:
                        data = upstream_image(output_format="jpeg", data=[{"b64_json": encoded}])
                    body = engine.GenerationInput(**payload(protocol=protocol, prompt="synthetic-private-description"))
                    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=data))
                    with self.assertLogs(logger, level=logging.DEBUG) as captured:
                        report = await engine.generate(body, transport)
                        logger.debug("unrelated caller")
                    self.assertEqual(report["status"], "success")
                    self.assertEqual((report["image"]["width"], report["image"]["height"]), size)
                    self.assertTrue(any("unrelated caller" in line for line in captured.output))
                    self.assertFalse(any("synthetic-private-description" in line for line in captured.output))
                    self.assertNotIn(b"synthetic-private-description", base64.b64decode(report["image"]["b64_json"]))

    async def test_failed_decode_does_not_silence_unrelated_or_reused_threads(self):
        logger = logging.getLogger("PIL.TiffImagePlugin")
        loop = asyncio.get_running_loop()
        worker_active = asyncio.Event()
        release = threading.Event()

        def failed_decode(_image):
            logger.debug("private decode")
            loop.call_soon_threadsafe(worker_active.set)
            if not release.wait(5):
                raise AssertionError("other thread did not run")
            raise OSError("invalid metadata")

        raw = synthetic_jpeg()
        with ThreadPoolExecutor(max_workers=1) as pool, self.assertLogs(logger, level=logging.DEBUG) as logs:
            with patch.object(engine.ImageOps, "exif_transpose", failed_decode):
                failure = loop.run_in_executor(pool, engine.normalize_png, raw, "image/jpeg")
                try:
                    await asyncio.wait_for(worker_active.wait(), 3)
                    logger.debug("unrelated during")
                finally:
                    release.set()
                with self.assertRaisesRegex(engine.InvalidImage, "invalid_image"):
                    await failure
            await loop.run_in_executor(pool, logger.debug, "unrelated after")
        self.assertEqual([r.getMessage() for r in logs.records if r.getMessage().startswith("unrelated")],
                         ["unrelated during", "unrelated after"])
        self.assertFalse(any("private decode" in line for line in logs.output))

    async def test_configurable_pixel_limits_report_observed_dimensions_without_resizing(self):
        data = gemini_response(inline_image(synthetic_png((1300, 1000))))
        def handler(request):
            self.assertNotIn("decode_limits", json.loads(request.content))
            return httpx.Response(200, json=data)

        for limits, reason in [({"max_megapixels": 1}, "max_megapixels"), ({"max_edge": 1200}, "max_edge"), ({}, None)]:
            body = engine.GenerationInput(**payload(protocol="gemini", decode_limits=limits))
            report = await engine.generate(body, httpx.MockTransport(handler))
            if reason:
                self.assertEqual(report["error_code"], "image_size_limit")
                self.assertEqual(report["diagnostics"]["exceeded_limit"], reason)
                self.assertEqual(report["diagnostics"]["image_width"], 1300)
                self.assertEqual(report["diagnostics"]["image_height"], 1000)
                self.assertNotIn("image", report)
            else:
                self.assertEqual((report["image"]["width"], report["image"]["height"]), (1300, 1000))

    async def test_inline_byte_limit_includes_allowance_for_base64(self):
        body = engine.GenerationInput(**payload(decode_limits={"max_image_mib": 1}))
        data = {"data": [{"b64_json": base64.b64encode(b"x" * (engine.MIB+1)).decode()}]}
        report = await engine.generate(body, httpx.MockTransport(lambda _: httpx.Response(200, json=data)))
        self.assertEqual(report["error_code"], "image_too_large")
        self.assertGreater(report["settings"]["max_response_bytes"], len(json.dumps(data)))
        self.assertGreater(engine.DEFAULT_LIMITS.response_bytes, 48 * engine.MIB)

    async def test_automatic_size_and_explicitly_declared_jpeg(self):
        result = {"output_format": "jpeg", "data": [{"b64_json": base64.b64encode(synthetic_jpeg()).decode()}]}
        report = await engine.generate(engine.GenerationInput(**payload(size="auto", quality="max")),
                                       httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["image"]["upstream_mime_type"], "image/jpeg")
        self.assertIsNone(report["size_matches"])

    async def test_custom_images_route_and_upstream_metadata_are_independent(self):
        body = engine.GenerationInput(**payload(base_url="https://synthetic.example/render",
                                                 url_mode="exact", model="relay/future:1", size="3840x2160"))

        def handler(request):
            self.assertEqual(str(request.url), body.base_url)
            self.assertEqual(json.loads(request.content)["model"], "relay/future:1")
            self.assertEqual(json.loads(request.content)["size"], "3840x2160")
            self.assertNotIn("x-goog-api-key", request.headers)
            data = upstream_image(created=123, model="reported-1", size="3840x2160", quality="high",
                                  output_format="png", background="opaque", taskIds=["private-task"],
                                  unknown_private="ignored-field")
            data["data"][0].update(height=2161, width=True, revised_prompt="private-rewrite",
                                   url="https://unvisited.example/private")
            return httpx.Response(200, json=data)

        report = await engine.generate(body, httpx.MockTransport(handler))
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["returned_model"], "reported-1")
        self.assertEqual(report["image_source"], "b64_json")
        self.assertEqual(report["upstream"]["task_count"], 1)
        self.assertEqual(report["upstream"]["size"], "3840x2160")
        self.assertEqual(report["upstream"]["height"], 2161)
        self.assertEqual(report["image"]["height"], 24)
        self.assertFalse(report["size_matches"])
        self.assertNotIn("width", report["upstream"])
        self.assertIn("revised_prompt", report["upstream"]["image_fields"])
        for forbidden in ("private-task", "private-rewrite", "unvisited.example", "unknown_private", "ignored-field"):
            self.assertNotIn(forbidden, json.dumps(report))

    async def test_gemini_wire_contract_jpeg_orientation_and_usage(self):
        calls = []
        body = engine.GenerationInput(**payload(protocol="gemini", model="models/next-4.1", aspect_ratio="16:9",
                                               image_size="4K", fetch_image_url=True))
        jpeg = synthetic_jpeg()
        data = gemini_response({"thought": True, **inline_image()}, {"text": "synthetic-private-text"},
            {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode()}},
            modelVersion="reported-4.1", responseId="synthetic-trace",
            usageMetadata={"promptTokenCount": 0, "candidatesTokenCount": 56, "totalTokenCount": True})

        def handler(request):
            calls.append(request.method)
            self.assertEqual(request.url.path, "/v1/models/next-4.1:generateContent")
            self.assertEqual(request.url.query, b"")
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.headers["x-goog-api-key"], body.api_key.get_secret_value())
            self.assertEqual(json.loads(request.content), {
                "contents": [{"role": "user", "parts": [{"text": body.prompt}]}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"],
                                     "imageConfig": {"aspectRatio": "16:9", "imageSize": "4K"}},
            })
            return httpx.Response(200, json=data)

        report = await engine.generate(body, httpx.MockTransport(handler))
        self.assertEqual(calls, ["POST"])
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["returned_model"], "reported-4.1")
        self.assertEqual(report["request_id"], "synthetic-trace")
        self.assertEqual(report["image_source"], "inlineData")
        self.assertEqual(report["usage"], {"input_tokens": 0, "output_tokens": 56})
        self.assertEqual(report["upstream"]["finish_reason"], "STOP")
        self.assertEqual(report["upstream"]["part_fields"], ["text", "inlineData", "thought"])
        self.assertEqual(report["image"]["upstream_mime_type"], "image/jpeg")
        self.assertIsNone(report["size_matches"])
        self.assertNotIn("synthetic-private-text", json.dumps(report))
        clean = base64.b64decode(report["image"]["b64_json"])
        self.assertNotIn(b"synthetic-private-description", clean)
        with Image.open(io.BytesIO(clean)) as image:
            self.assertEqual((image.format, image.size), ("PNG", (16, 24)))
            self.assertFalse(image.getexif())

    async def test_optional_image_config_and_gemini_model_fingerprint(self):
        def handler(request):
            generation = json.loads(request.content)["generationConfig"]
            self.assertNotIn("imageConfig", generation)
            inline = {"inline_data": {"mime_type": "image/png", "data": inline_image()["inlineData"]["data"]}}
            return httpx.Response(200, json=gemini_response(inline, responseId=payload()["api_key"],
                                                          modelVersion=payload()["api_key"]))

        fingerprints = []
        for model in ("id-1", "id-2", "models/id-1"):
            body = engine.GenerationInput(**payload(protocol="gemini", model=model))
            report = await engine.generate(body, httpx.MockTransport(handler))
            self.assertEqual(report["status"], "success")
            self.assertIsNone(report["returned_model"])
            self.assertIsNone(report["request_id"])
            self.assertIsNone(report["usage"])
            fingerprints.append(report["request_fingerprint"])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        self.assertEqual(fingerprints[0], fingerprints[2])

    async def test_gemini_non_image_filtering_and_structural_errors(self):
        cases = [
            ({"promptFeedback": {"blockReason": "SAFETY"}}, "generation_blocked"),
            (gemini_response(inline_image(), reason="IMAGE_SAFETY"), "generation_blocked"),
            (gemini_response(inline_image(), reason="MAX_TOKENS"), "generation_incomplete"),
            (gemini_response(inline_image(), reason="NO_IMAGE"), "missing_image"),
            (gemini_response({"text": "only text"}), "missing_image"),
            (gemini_response({"thought": True, **inline_image()}), "missing_image"),
            (gemini_response(inline_image(), inline_image()), "missing_image"),
            (gemini_response({"inlineData": None}), "invalid_response"),
            (gemini_response({"inlineData": {"mimeType": "text/plain"}}), "unexpected_image_format"),
            (gemini_response({"inlineData": {**inline_image()["inlineData"], "mimeType": "image/jpeg"}}),
             "unexpected_image_format"),
            (gemini_response({"inlineData": {"data": "???", "mimeType": "image/png"}}), "invalid_image"),
            ({"error": {"message": "private-message"}}, "upstream_error"),
            ({"candidates": []}, "missing_image"),
        ]
        for response, expected in cases:
            with self.subTest(error=expected):
                body = engine.GenerationInput(**payload(protocol="gemini"))
                report = await engine.generate(body, httpx.MockTransport(lambda _: httpx.Response(200, json=response)))
                self.assertEqual(report["error_code"], expected)
                self.assertEqual(report["http_status"], 200)
                self.assertEqual(report["status"], "failed")
                self.assertNotIn("image", report)
                self.assertNotIn("private-message", json.dumps(report))

    async def test_nonpixel_idat_payload_is_removed_from_download(self):
        marker = b"synthetic-hidden-private-text"
        for inside_stream in (False, True):
            chunks = []
            for kind, data in png_chunks(synthetic_png()):
                if kind == b"IDAT":
                    data = zlib.compress(zlib.decompress(data) + marker) if inside_stream else data + marker
                chunks.append((kind, data))
            raw = make_png(chunks)
            report = await engine.generate(engine.GenerationInput(**payload()), httpx.MockTransport(
                lambda _: httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(raw).decode()}]})))
            self.assertEqual(report["status"], "success")
            clean = base64.b64decode(report["image"]["b64_json"])
            self.assertNotIn(marker, clean)
            compressed = b"".join(data for kind, data in png_chunks(clean) if kind == b"IDAT")
            self.assertNotIn(marker, zlib.decompress(compressed))
            with Image.open(io.BytesIO(clean)) as image:
                self.assertEqual(image.getpixel((0, 0)), (21, 93, 80, 255))
                self.assertEqual(image.size, (16, 24))

    async def test_exact_request_and_safe_response(self):
        calls = []
        body = engine.GenerationInput(**payload())
        def handler(request):
            calls.append(request)
            sent = json.loads(request.content)
            self.assertEqual(sent, {"model": "gpt-image-2", "prompt": body.prompt, "n": 1,
                                   "size": "1024x1536", "quality": "high", "output_format": "png"})
            self.assertEqual(request.headers["authorization"], "Bearer synthetic-ephemeral-key")
            return httpx.Response(200, json=upstream_image(model="gpt-image-2", usage={"output_tokens": 12}),
                                  headers={"x-request-id": "synthetic-request"})
        report = await engine.generate(body, httpx.MockTransport(handler))
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["returned_model"], "gpt-image-2")
        self.assertFalse(report["size_matches"])
        self.assertGreaterEqual(report["total_seconds"], report["upstream_seconds"])
        encoded = json.dumps(report)
        for prohibited in [body.prompt, body.api_key.get_secret_value(), body.base_url]:
            self.assertNotIn(prohibited, encoded)

    async def test_model_absence_stays_null_and_foreign_model_is_not_certified(self):
        for model in [None, "different-model", "synthetic-ephemeral-key"]:
            report = await engine.generate(engine.GenerationInput(**payload()), httpx.MockTransport(
                lambda _: httpx.Response(200, json=upstream_image(model=model))))
            self.assertEqual(report["returned_model"], None if model in (None, "synthetic-ephemeral-key") else model)
            self.assertNotIn("authentic", report)

    async def test_http_errors_do_not_retry_or_leak_response_body(self):
        for status, expected in [(401, "authentication_failed"), (403, "authentication_failed"),
                                 (429, "rate_limited"), (500, "upstream_http_error"),
                                 (302, "redirect_rejected")]:
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(status, text="synthetic private error body",
                                      headers={"location": "https://unvisited.example", "x-request-id": "synthetic-ephemeral-key"})
            report = await engine.generate(engine.GenerationInput(**payload()), httpx.MockTransport(handler))
            self.assertEqual(report["error_code"], expected)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(report["request_id"])
            self.assertNotIn("synthetic private", json.dumps(report))

    async def test_invalid_responses_are_classified(self):
        cases = [(b"not json", "invalid_json"), ([], "invalid_response"),
                 ({"data": []}, "missing_image"),
                 ({"data": [{"url": "https://unvisited.example/image"}]}, "image_url_only"),
                 ({"error": {"message": "synthetic failure"}}, "upstream_error"),
                 ({"data": [{"b64_json": "%%%"}]}, "invalid_image")]
        for value, expected in cases:
            response = httpx.Response(200, content=value) if isinstance(value, bytes) else httpx.Response(200, json=value)
            report = await engine.generate(engine.GenerationInput(**payload()), httpx.MockTransport(lambda _: response))
            self.assertEqual(report["error_code"], expected)
            self.assertNotIn("image", report)

    async def test_deadline_cancels_upstream_and_reports_unknown_result(self):
        cancelled = asyncio.Event()
        async def handler(_request):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        report = await engine.generate(engine.GenerationInput(**payload(timeout_seconds=1)), httpx.MockTransport(handler))
        self.assertTrue(cancelled.is_set())
        self.assertEqual(report["error_code"], "timeout_result_unknown")

    async def test_response_limit_and_connection_failure(self):
        body = engine.GenerationInput(**payload(decode_limits={"max_image_mib": 1}))
        report = await engine.generate(body, httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"x" * (body.decode_limits.response_bytes + 1))))
        self.assertEqual(report["error_code"], "response_too_large")
        def unavailable(request):
            raise httpx.ConnectError("synthetic-ephemeral-key", request=request)
        report = await engine.generate(engine.GenerationInput(**payload()), httpx.MockTransport(unavailable))
        self.assertEqual(report["error_code"], "connection_failed")
        self.assertNotIn("synthetic-ephemeral-key", json.dumps(report))

    async def test_no_confirmation_means_no_transport(self):
        with self.assertRaises(ValueError):
            await engine.generate(engine.GenerationInput(**payload(confirm_live=False)))


class ImageLinkTests(unittest.IsolatedAsyncioTestCase):
    link = "https://media.example/synthetic/file?signature=synthetic-private-signed"

    async def test_each_protocol_reads_one_image_only_with_permission(self):
        for protocol, source, mime, content in [("openai-images", "url", "image/png", synthetic_png()),
                                                ("gemini", "fileData", "image/jpeg", synthetic_jpeg())]:
            for allow in (False, True):
                with self.subTest(protocol=protocol, allow=allow):
                    calls = []
                    body = engine.GenerationInput(**payload(protocol=protocol, fetch_image_url=allow))

                    def handler(request):
                        calls.append(request.method)
                        if request.method == "POST":
                            result = ({"data": [{"url": self.link}]} if source == "url" else
                                      gemini_response({"fileData": {"fileUri": self.link, "mimeType": mime}}))
                            return httpx.Response(200, json=result, headers={"set-cookie": "test=secret; Domain=.example"})
                        self.assertEqual(str(request.url), self.link)
                        for name in ("authorization", "x-goog-api-key", "cookie", "referer", "proxy-authorization"):
                            self.assertNotIn(name, request.headers)
                        self.assertEqual(request.content, b"")
                        return httpx.Response(200, content=content, headers={"Content-Type": mime})

                    with self.assertNoLogs("httpx", level=logging.DEBUG), self.assertLogs("image_quality.progress") as logs:
                        report = await engine.generate(body, httpx.MockTransport(handler))
                    for secret in (body.prompt, body.api_key.get_secret_value(), body.base_url,
                                   "synthetic-private-signed", "media.example"):
                        self.assertNotIn(secret, json.dumps(report) + str(logs.output))
                    self.assertEqual(report["image_source"], source)
                    if not allow:
                        self.assertEqual(calls, ["POST"])
                        self.assertEqual(report["error_code"], "image_url_only")
                        self.assertNotIn("image", report)
                    else:
                        self.assertEqual(calls, ["POST", "GET"])
                        self.assertEqual(report["status"], "success")
                        self.assertEqual(report["diagnostics"]["media_received_bytes"], len(content))
                        self.assertEqual(report["image"]["upstream_mime_type"], mime)
                        self.assertEqual(report["image"]["mime_type"], "image/png")

    async def test_no_retries_redirects_wrong_media_or_oversized_downloads(self):
        for status, mime, data, expected in [
            (302, "image/png", b"", "image_download_failed"), (403, "image/png", b"", "image_download_failed"),
            (200, "text/html", b"<html>", "unexpected_image_format"),
            (200, "image/jpeg", synthetic_png(), "unexpected_image_format"),
            (200, "image/png", b"wrong-format", "unexpected_image_format"),
            (200, "image/png", b"x"*(engine.MIB+1), "image_download_too_large"),
        ]:
            calls = []
            def handler(request):
                calls.append(request.method)
                if request.method == "POST":
                    return httpx.Response(200, json=gemini_response({"file_data": {"file_uri": self.link}}))
                return httpx.Response(status, content=data, headers={"Content-Type": mime, "Location": self.link})

            with self.subTest(error=expected):
                body = engine.GenerationInput(**payload(protocol="gemini", fetch_image_url=True,
                                                         decode_limits={"max_image_mib": 1}))
                report = await engine.generate(body, httpx.MockTransport(handler))
                self.assertEqual(calls, ["POST", "GET"])
                self.assertEqual(report["error_code"], expected)
                self.assertEqual(report["diagnostics"]["media_http_status"], status)
                self.assertEqual(report["http_status"], 200)
                self.assertNotIn("image", report)
                self.assertNotIn("media.example", json.dumps(report))

    async def test_rejects_private_or_echoed_links_before_get(self):
        body = engine.GenerationInput(**payload(fetch_image_url=True))
        for url in ("http://media.example/file", "https://localhost/file", "https://127.0.0.1/file",
                    "https://[::1]/file", "https://10.0.0.1/file", "https://media.example:8080/path",
                    "https://user@media.example/file", "https://media.example/#fragment", "file:///etc",
                    self.link + "&q=" + quote(quote(body.prompt)), self.link + "&q=" + body.api_key.get_secret_value()):
            calls = []
            def handler(request):
                calls.append(request.method)
                return httpx.Response(200, json={"data": [{"url": url}]})

            report = await engine.generate(body, httpx.MockTransport(handler))
            self.assertEqual(calls, ["POST"])
            self.assertEqual(report["error_code"], "image_url_rejected")
            self.assertNotIn(url, json.dumps(report))

    async def test_private_dns_cannot_inherit_endpoint_allowlist(self):
        rows = [(None, None, None, None, (ip, 443)) for ip in ("8.8.8.8", "127.0.0.1")]
        with patch.dict(os.environ, {"PLATFORM_EGRESS_ALLOWLIST": "media.example"}), \
                patch.object(network.socket, "getaddrinfo", return_value=rows), \
                patch.object(network.AutoBackend, "connect_tcp", side_effect=AssertionError("connection attempted")):
            self.assertTrue(network.permitted("media.example", "127.0.0.1"))
            transport = network.guarded_transport(public_only=True)
            async with transport:
                with self.assertRaises(httpx.ConnectError) as caught:
                    await transport.handle_async_request(httpx.Request("GET", self.link))
                self.assertTrue(network.socket_egress_denied(caught.exception))

    async def test_timeout_connection_failure_and_denied_dns_do_not_repeat_post(self):
        for exc, expected in [
            (httpx.ReadTimeout("private"), "image_download_timeout"),
            (httpx.ConnectError("private"), "image_download_failed"),
            (network.SocketEgressDenied("private"), "image_url_rejected"),
        ]:
            calls = []
            def handler(request):
                calls.append(request.method)
                if request.method == "POST":
                    return httpx.Response(200, json={"data": [{"url": self.link}]})
                if isinstance(exc, httpcore.ConnectError):
                    raise httpx.ConnectError("denied") from exc
                raise exc

            report = await engine.generate(engine.GenerationInput(**payload(fetch_image_url=True)),
                                           httpx.MockTransport(handler))
            self.assertEqual(calls, ["POST", "GET"])
            self.assertEqual(report["error_code"], expected)
            self.assertNotIn("private", json.dumps(report))


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app("image-quality")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://testserver")
        api.app.state.upstream_transport = httpx.MockTransport(lambda _: httpx.Response(200, json=upstream_image()))

    async def asyncTearDown(self):
        api.app.state.upstream_transport = None
        await self.client.aclose()

    async def test_mount_static_resources_and_platform_registration(self):
        info = (await self.client.get("/api/platform")).json()
        self.assertEqual(info["features"], [{"id": "image-quality", "name": "生图模型质量测试", "url": "/image-quality/"}])
        for url in ["/image-quality/", "/image-quality/assets/app.js", "/image-quality/assets/app.css"]:
            self.assertEqual((await self.client.get(url)).status_code, 200)

    async def test_validation_and_confirmation_never_echo_key(self):
        for body, status in [(payload(confirm_live=False), 400), (payload(model="invalid model"), 422),
                             (payload(protocol="gemini", fetch_image_url=True, confirm_live=False), 400),
                             (payload(protocol="gemini", model="bad/route"), 422)]:
            response = await self.client.post("/image-quality/api/generate", json=body)
            self.assertEqual(response.status_code, status)
            self.assertNotIn(body["api_key"], response.text)
            self.assertNotIn(body["prompt"], response.text)

    async def test_options_and_custom_generation_without_discovery(self):
        calls = []

        def handler(request):
            calls.append(request.method)
            return httpx.Response(200, json=gemini_response(inline_image()))

        api.app.state.upstream_transport = httpx.MockTransport(handler)
        options = (await self.client.get("/image-quality/api/options")).json()
        self.assertIn("gpt-image-2", options["models"]["openai-images"])
        self.assertIn("gemini-3.1-flash-image", options["models"]["gemini"])
        self.assertIn("4K", options["image_sizes"])
        self.assertIn("16:9", options["aspect_ratios"])
        config = payload(protocol="gemini", model="future-2029-novel")
        path = "/image-quality/api/generate"
        self.assertEqual((await self.client.post(path, json={**config, "confirm_live": False})).status_code, 400)
        self.assertEqual(calls, [])
        response = await self.client.post(path, json=config)
        self.assertEqual(calls, ["POST"])
        self.assertEqual(response.json()["settings"]["model"], config["model"])
        self.assertEqual(response.json()["status"], "success")

    async def test_actual_api_response_and_no_persistence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PLATFORM_DATA_DIR": tmp}):
            response = await self.client.post("/image-quality/api/generate", json=payload())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "success")
            self.assertEqual(list(Path(tmp).rglob("*")), [])
            self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_authentication_and_cross_site_guard(self):
        response = await self.client.post("/image-quality/api/generate", json=payload(),
                                          headers={"origin": "https://untrusted.example"})
        self.assertEqual(response.status_code, 403)
        with patch.dict(os.environ, {"PLATFORM_USERNAME": "synthetic", "PLATFORM_PASSWORD": "synthetic-test-password"}):
            secured = create_app("image-quality")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=secured), base_url="http://testserver") as client:
            self.assertEqual((await client.get("/image-quality/")).status_code, 401)

    async def test_disconnect_cancels_operation(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def blocked(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        class Disconnected:
            async def is_disconnected(self):
                await started.wait()
                return True
        with patch.object(api, "generate", blocked):
            with self.assertRaises(api.HTTPException) as error:
                await api.create_image(engine.GenerationInput(**payload()), Disconnected())
        self.assertEqual(error.exception.status_code, 499)
        self.assertTrue(cancelled.is_set())
