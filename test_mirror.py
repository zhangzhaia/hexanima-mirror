#!/usr/bin/env python3
"""Offline unit tests for hexanima-mirror (no external network required)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import build_catalog
import dl_pack
import mirror_server


class _FakeUpstreamHandler(BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _handle(self, send_body: bool) -> None:
        data = self.files.get(self.path)
        if data is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            start_s, end_s = rng[len("bytes="):].split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(data) - 1
            chunk = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            if send_body:
                self.wfile.write(chunk)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def do_GET(self) -> None:
        self._handle(send_body=True)

    def do_HEAD(self) -> None:
        self._handle(send_body=False)


class TestUpstreamMapping(unittest.TestCase):
    def test_valid_path_mapping(self) -> None:
        url = mirror_server.upstream_for(
            "/mirror/ayanoby~anima-npu-packs/models/real29/hdr.bin",
            "https://hf-mirror.com",
        )
        self.assertEqual(
            url,
            "https://hf-mirror.com/ayanoby/anima-npu-packs/resolve/main/models/real29/hdr.bin",
        )

    def test_rejects_traversal_and_invalid_paths(self) -> None:
        for bad in (
            "/mirror/a~b/../../etc/passwd",
            "/mirror/a~b/%2e%2e/secret",
            "/mirror/no-tilde/file.bin",
            "/other/path",
            "/mirror/a~b/",
        ):
            self.assertIsNone(mirror_server.upstream_for(bad))


class TestCatalogRewriter(unittest.TestCase):
    def test_rewrite_catalog_and_v73_injection(self) -> None:
        raw = {
            "version": 10,
            "min_app": "1.8.2",
            "packs": {
                "demo": {
                    "url": "https://huggingface.co/owner/repo/resolve/main/models/demo/",
                    "size": 1234,
                }
            },
            "models": [{"id": "demo"}],
        }
        rewritten = build_catalog.rewrite_catalog(raw)
        self.assertEqual(
            rewritten["packs"]["demo"]["path"],
            "/mirror/owner~repo/models/demo/",
        )
        self.assertNotIn("url", rewritten["packs"]["demo"])
        self.assertIn("anima-common@v73", rewritten["packs"])
        self.assertEqual(
            rewritten["packs"]["anima-common@v73"]["arch"],
            "v73",
        )


class TestProxyAndDownloader(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.payload = b"0123456789abcdefghijklmnopqrstuvwxyz" * 100
        self.payload_sha = hashlib.sha256(self.payload).hexdigest()

        manifest = {
            "files": [
                {
                    "path": "weights/part0.bin",
                    "size": len(self.payload),
                    "sha256": self.payload_sha,
                }
            ]
        }
        _FakeUpstreamHandler.files = {
            "/owner/repo/resolve/main/weights/part0.bin": self.payload,
            "/owner/repo/resolve/main/manifest.json": json.dumps(manifest).encode("utf-8"),
        }

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstreamHandler)
        self.upstream_port = self.upstream.server_address[1]
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()

        self.catalog_file = os.path.join(self.tmpdir.name, "catalog10.json")
        with open(self.catalog_file, "w", encoding="utf-8") as fh:
            json.dump({"version": 10, "packs": {}, "models": []}, fh)

        self.proxy = mirror_server.MirrorHTTPServer(
            ("127.0.0.1", 0),
            mirror_server.MirrorRequestHandler,
            catalog_path=self.catalog_file,
            upstream=f"http://127.0.0.1:{self.upstream_port}",
        )
        self.proxy_port = self.proxy.server_address[1]
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.proxy.shutdown()
        self.proxy.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.tmpdir.cleanup()

    def test_health_and_catalog(self) -> None:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.proxy_port}/health"
        ) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(info["status"], "ok")
            self.assertTrue(info["catalog_ready"])

        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.proxy_port}/catalog10.json"
        ) as resp:
            cat = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(cat["version"], 10)

    def test_range_and_head_proxy(self) -> None:
        url = f"http://127.0.0.1:{self.proxy_port}/mirror/owner~repo/weights/part0.bin"
        req = urllib.request.Request(url, headers={"Range": "bytes=10-29"})
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.getcode(), 206)
            self.assertEqual(resp.read(), self.payload[10:30])

        head_req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(head_req) as resp:
            self.assertEqual(resp.getcode(), 200)
            self.assertEqual(int(resp.headers["Content-Length"]), len(self.payload))

    def test_resumable_download_and_sha256_verification(self) -> None:
        dst_dir = os.path.join(self.tmpdir.name, "out")
        partial_path = os.path.join(dst_dir, "weights", "part0.bin")
        os.makedirs(os.path.dirname(partial_path), exist_ok=True)
        # Seed a valid partial prefix so download_pack resumes via HTTP Range.
        with open(partial_path, "wb") as fh:
            fh.write(self.payload[:50])

        ok = dl_pack.download_pack(
            f"http://127.0.0.1:{self.upstream_port}/owner/repo/resolve/main",
            dst_dir,
        )
        self.assertTrue(ok)
        self.assertEqual(dl_pack.sha256_file(partial_path), self.payload_sha)


if __name__ == "__main__":
    unittest.main()
