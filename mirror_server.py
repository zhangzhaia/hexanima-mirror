#!/usr/bin/env python3
"""Local HuggingFace mirror proxy for HexAnima model packs.

Rewrites HexAnima catalog URLs to relative paths served locally and streams
model manifests and sharded weights from a configurable HuggingFace mirror
(default: https://hf-mirror.com) with full HTTP Range (206) support so
HexAnima's built-in resume and SHA-256 verification work unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

DEFAULT_UPSTREAM = "https://hf-mirror.com"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
CHUNK_SIZE = 262144
CATALOG_NAMES = frozenset(
    f"catalog{i}.json" for i in range(2, 16)
) | {"catalog.json"}

_MIRROR_RE = re.compile(r"^/mirror/([A-Za-z0-9._-]+)~([A-Za-z0-9._-]+)/(.*)$")


def make_ssl_context(insecure: bool = False) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def upstream_for(path: str, upstream: str = DEFAULT_UPSTREAM) -> Optional[str]:
    """Map /mirror/<owner>~<repo>/<subpath> to an upstream HuggingFace resolve URL.

    Rejects empty subpaths and path traversal attempts.
    """
    clean_path = urllib.parse.unquote(path.split("?", 1)[0])
    match = _MIRROR_RE.match(clean_path)
    if not match:
        return None
    owner, repo, subpath = match.groups()
    if not subpath or subpath.startswith("/"):
        return None
    normalized = posixpath.normpath(subpath)
    if normalized in (".", "..") or normalized.startswith("../") or "/../" in normalized:
        return None
    encoded_sub = urllib.parse.quote(normalized, safe="/-_.~")
    base = upstream.rstrip("/")
    return f"{base}/{owner}/{repo}/resolve/main/{encoded_sub}"


class MirrorHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        catalog_path: str,
        upstream: str = DEFAULT_UPSTREAM,
        timeout: int = 60,
        insecure: bool = False,
    ) -> None:
        super().__init__(server_address, handler_cls)
        self.catalog_path = catalog_path
        self.upstream = upstream.rstrip("/")
        self.timeout = timeout
        self.ssl_context = make_ssl_context(insecure=insecure)


class MirrorRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: MirrorHTTPServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(f"{time.strftime('%H:%M:%S')} {fmt % args}\n")

    def _send_bytes(
        self,
        code: int,
        payload: bytes,
        content_type: str = "text/plain; charset=utf-8",
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _serve_health(self) -> None:
        body = json.dumps(
            {
                "status": "ok",
                "upstream": self.server.upstream,
                "catalog_ready": os.path.isfile(self.server.catalog_path),
            }
        ).encode("utf-8")
        self._send_bytes(200, body, "application/json; charset=utf-8")

    def _serve_catalog(self) -> None:
        path = self.server.catalog_path
        if not os.path.isfile(path):
            self._send_bytes(
                500,
                b"catalog file missing; run build_catalog.py first\n",
            )
            return
        with open(path, "rb") as fh:
            data = fh.read()
        self._send_bytes(200, data, "application/json; charset=utf-8")

    def _serve_proxy(self) -> None:
        target = upstream_for(self.path, self.server.upstream)
        if not target:
            self._send_bytes(404, b"unknown mirror path\n")
            return

        headers = {"User-Agent": "hexanima-mirror/0.1"}
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng

        method = "HEAD" if self.command == "HEAD" else "GET"
        req = urllib.request.Request(target, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(
                req,
                timeout=self.server.timeout,
                context=self.server.ssl_context,
            )
        except urllib.error.HTTPError as exc:
            self._send_bytes(exc.code, b"")
            return
        except Exception as exc:
            sys.stderr.write(f"UPSTREAM FAIL {target}: {exc}\n")
            self._send_bytes(502, b"upstream request failed\n")
            return

        try:
            status = resp.getcode()
            self.send_response(status if status in (200, 206) else 200)
            self.send_header(
                "Content-Type",
                resp.headers.get("Content-Type", "application/octet-stream"),
            )
            content_length = resp.headers.get("Content-Length")
            content_range = resp.headers.get("Content-Range")
            if content_length:
                self.send_header("Content-Length", content_length)
            if content_range:
                self.send_header("Content-Range", content_range)
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

            if self.command == "HEAD":
                return

            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            resp.close()

    def do_GET(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean == "/" or clean.strip("/") in ("health", "status"):
            self._serve_health()
            return
        if clean.lstrip("/") in CATALOG_NAMES:
            self._serve_catalog()
            return
        self._serve_proxy()

    def do_HEAD(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean == "/" or clean.strip("/") in ("health", "status"):
            self._serve_health()
            return
        if clean.lstrip("/") in CATALOG_NAMES:
            self._serve_catalog()
            return
        self._serve_proxy()


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Local HuggingFace mirror proxy for HexAnima."
    )
    parser.add_argument(
        "port_pos",
        nargs="?",
        type=int,
        help="Optional positional port (default: 8787).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Listen port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--upstream",
        default=os.environ.get("HF_ENDPOINT", DEFAULT_UPSTREAM),
        help=f"Upstream HuggingFace mirror base URL (default: {DEFAULT_UPSTREAM}).",
    )
    parser.add_argument(
        "--catalog",
        default=os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "catalog10.json"
        ),
        help="Path to the rewritten catalog JSON file.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Upstream request timeout in seconds (default: 60).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification for environments lacking CA bundles.",
    )
    args = parser.parse_args(argv)
    if args.port is None:
        args.port = args.port_pos if args.port_pos is not None else DEFAULT_PORT
    return args


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    srv = MirrorHTTPServer(
        (args.host, args.port),
        MirrorRequestHandler,
        catalog_path=args.catalog,
        upstream=args.upstream,
        timeout=args.timeout,
        insecure=args.insecure,
    )
    print(
        f"hexanima-mirror listening on http://{args.host}:{args.port}/ "
        f"(upstream={srv.upstream}, catalog={srv.catalog_path})",
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
