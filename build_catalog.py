#!/usr/bin/env python3
"""Rewrite an upstream HexAnima catalog JSON for local mirror proxying.

Converts absolute https://huggingface.co/<owner>/<repo>/resolve/main/<subpath>
pack URLs into relative /mirror/<owner>~<repo>/<subpath> paths so mirror_server.py
can stream every manifest and shard from a configurable mirror.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from typing import Any, Optional

from mirror_server import DEFAULT_UPSTREAM, make_ssl_context

DEFAULT_CATALOG_PATH = "ayanoby/anima-npu-packs/resolve/main/catalog10.json"
DEFAULT_V73_REPO = "GrimmDev-Glitch/hexanima-packs"

_HF_URL_RE = re.compile(
    r"^https?://[^/]+/([^/]+)/([^/]+)/resolve/main/?(.*)$"
)


def to_mirror_path(url: str) -> Optional[str]:
    """Convert an upstream resolve URL to a /mirror/<owner>~<repo>/<subpath> path."""
    match = _HF_URL_RE.match(url.strip())
    if not match:
        return None
    owner, repo, sub = match.groups()
    return f"/mirror/{owner}~{repo}/{sub}"


def rewrite_catalog(
    catalog: dict[str, Any],
    *,
    v73_repo: Optional[str] = DEFAULT_V73_REPO,
) -> dict[str, Any]:
    """Rewrite all pack URLs in a catalog dict to relative mirror paths."""
    out: dict[str, Any] = {
        "version": catalog.get("version", 10),
        "min_app": catalog.get("min_app", "1.8.2"),
        "packs": {},
        "models": catalog.get("models", []),
    }
    for key, value in catalog.get("packs", {}).items():
        if not isinstance(value, dict):
            continue
        entry = {k: v for k, v in value.items() if k != "url"}
        if "url" in value:
            rel_path = to_mirror_path(str(value["url"]))
            if rel_path is None:
                print(f"SKIP (unsupported url): {key}", file=sys.stderr)
                continue
            entry["path"] = rel_path
        elif "path" not in entry:
            print(f"SKIP (no url or path): {key}", file=sys.stderr)
            continue
        out["packs"][key] = entry

    if v73_repo and "anima-common@v73" not in out["packs"]:
        repo_slug = v73_repo.strip("/").replace("/", "~")
        out["packs"]["anima-common@v73"] = {
            "path": f"/mirror/{repo_slug}/common_v73/",
            "arch": "v73",
        }
    return out


def fetch_json(url: str, *, timeout: int = 40, insecure: bool = False) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "hexanima-mirror/0.1"})
    ctx = make_ssl_context(insecure=insecure)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch and rewrite HexAnima catalog10.json for local mirror proxying."
    )
    parser.add_argument(
        "--source-url",
        default=None,
        help="Full URL to upstream catalog JSON (overrides --upstream).",
    )
    parser.add_argument(
        "--upstream",
        default=os.environ.get("HF_ENDPOINT", DEFAULT_UPSTREAM),
        help=f"Upstream HuggingFace mirror base URL (default: {DEFAULT_UPSTREAM}).",
    )
    parser.add_argument(
        "--output",
        default="catalog10.json",
        help="Output path for rewritten catalog JSON (default: catalog10.json).",
    )
    parser.add_argument(
        "--v73-repo",
        default=DEFAULT_V73_REPO,
        help="Optional <owner>/<repo> providing common_v73 for Hexagon V73 devices.",
    )
    parser.add_argument(
        "--no-v73",
        action="store_true",
        help="Do not inject the extra anima-common@v73 pack entry.",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    source_url = args.source_url or f"{args.upstream.rstrip('/')}/{DEFAULT_CATALOG_PATH}"
    catalog = fetch_json(source_url, insecure=args.insecure)
    rewritten = rewrite_catalog(
        catalog,
        v73_repo=None if args.no_v73 else args.v73_repo,
    )
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(rewritten, fh, ensure_ascii=False, indent=2)
    print(
        f"wrote {args.output}: {len(rewritten['packs'])} packs, "
        f"{len(rewritten['models'])} models"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
