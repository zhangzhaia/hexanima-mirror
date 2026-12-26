#!/usr/bin/env python3
"""Resumable SHA-256 verified downloader for HexAnima model packs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Optional

from mirror_server import DEFAULT_UPSTREAM, make_ssl_context

HASH_CHUNK = 1 << 22
READ_CHUNK = 1 << 18

BUILTIN_PACKS = {
    "common_v73": "GrimmDev-Glitch/hexanima-packs/resolve/main/common_v73",
    "common_v79": "ayanoby/anima-npu-packs/resolve/main/common_v79",
    "real29": "ayanoby/anima-npu-packs/resolve/main/models/real29",
    "real29base": "ayanoby/anima-npu-packs/resolve/main/models/real29base",
    "moss": "ayanoby/hexanima-moss-packs/resolve/main",
}


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_manifest(
    url: str,
    *,
    retries: int = 5,
    timeout: int = 60,
    insecure: bool = False,
) -> dict[str, Any]:
    ctx = make_ssl_context(insecure=insecure)
    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "hexanima-mirror/0.1"}
            )
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(attempt * 2, 10))
    assert last_err is not None
    raise last_err


def download_file(
    url: str,
    dst: str,
    expected_size: int,
    expected_sha256: str,
    *,
    retries: int = 8,
    timeout: int = 90,
    insecure: bool = False,
) -> bool:
    """Download a file with HTTP Range resume and strict size + SHA-256 checks."""
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    if (
        os.path.isfile(dst)
        and os.path.getsize(dst) == expected_size
        and sha256_file(dst) == expected_sha256
    ):
        print(f"  ok (cached) {os.path.basename(dst)}")
        return True

    ctx = make_ssl_context(insecure=insecure)
    for attempt in range(1, retries + 1):
        have = os.path.getsize(dst) if os.path.isfile(dst) else 0
        if have > expected_size:
            os.remove(dst)
            have = 0

        headers = {"User-Agent": "hexanima-mirror/0.1"}
        if have > 0:
            headers["Range"] = f"bytes={have}-"

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                status = resp.getcode()
                # If the server ignored Range and returned 200, restart cleanly.
                mode = "ab" if (have > 0 and status == 206) else "wb"
                with open(dst, mode) as out:
                    while True:
                        chunk = resp.read(READ_CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
        except Exception as exc:
            print(f"  retry {attempt}/{retries}: {type(exc).__name__}")
            time.sleep(min(2 * attempt, 15))
            continue

        if (
            os.path.isfile(dst)
            and os.path.getsize(dst) == expected_size
            and sha256_file(dst) == expected_sha256
        ):
            print(f"  ok {os.path.basename(dst)} ({expected_size / 1e6:.2f} MB)")
            return True

        print(f"  size/hash mismatch on attempt {attempt}/{retries}")
        if os.path.isfile(dst) and os.path.getsize(dst) >= expected_size:
            os.remove(dst)

    print(f"  FAILED {os.path.basename(dst)}")
    return False


def download_pack(
    base_url: str,
    dst_dir: str,
    *,
    retries: int = 8,
    insecure: bool = False,
) -> bool:
    base = base_url.rstrip("/")
    manifest = fetch_manifest(f"{base}/manifest.json", insecure=insecure)
    files = manifest.get("files", [])
    total = sum(int(item["size"]) for item in files)
    print(f"pack: {base} ({len(files)} files, {total / 1e9:.2f} GB) -> {dst_dir}")

    for idx, item in enumerate(files, 1):
        rel = item["path"].lstrip("/")
        size = int(item["size"])
        sha = str(item["sha256"])
        target = os.path.join(dst_dir, rel)
        print(f" [{idx}/{len(files)}] {rel} ({size / 1e6:.1f} MB)")
        if not download_file(
            f"{base}/{rel}",
            target,
            size,
            sha,
            retries=retries,
            insecure=insecure,
        ):
            return False
    return True


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download HexAnima model packs with Range resume and SHA-256 checks."
    )
    parser.add_argument(
        "pack",
        nargs="?",
        default=None,
        help=f"Built-in pack name ({', '.join(BUILTIN_PACKS)}) or omit when using --base-url.",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Custom base URL containing manifest.json (overrides built-in pack name).",
    )
    parser.add_argument(
        "--upstream",
        default=os.environ.get("HF_ENDPOINT", DEFAULT_UPSTREAM),
        help=f"Upstream HuggingFace mirror base URL (default: {DEFAULT_UPSTREAM}).",
    )
    parser.add_argument(
        "--output",
        default="./model-packs",
        help="Destination root directory (default: ./model-packs).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=8,
        help="Retry attempts per file (default: 8).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.base_url:
        ok = download_pack(
            args.base_url,
            args.output,
            retries=args.retries,
            insecure=args.insecure,
        )
        return 0 if ok else 1

    if not args.pack or args.pack not in BUILTIN_PACKS:
        print(
            "Choose a pack or pass --base-url. Built-in packs:",
            ", ".join(BUILTIN_PACKS),
        )
        return 2

    base = f"{args.upstream.rstrip('/')}/{BUILTIN_PACKS[args.pack]}"
    dst = os.path.join(args.output, args.pack)
    ok = download_pack(base, dst, retries=args.retries, insecure=args.insecure)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
