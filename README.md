# hexanima-mirror

Lightweight, zero-dependency Python tooling for mirroring and downloading [HexAnima](https://github.com/ayanoby/hexanima) on-device Qualcomm Hexagon NPU model packs through a configurable HuggingFace mirror (such as `hf-mirror.com`).

HexAnima's Android app natively permits loopback `http://127.0.0.1` custom sources while keeping its built-in per-shard SHA-256 verification and HTTP `Range` resume intact. `hexanima-mirror` rewrites upstream `catalog10.json` entries to relative paths and proxies requests locally without modifying the APK.

## Features

- **Zero third-party dependencies**: runs on Python 3.9+ standard library only (ideal for Termux, proot Ubuntu on Android, or desktop).
- **Catalog rewriter (`build_catalog.py`)**: converts absolute HuggingFace pack URLs into relative `/mirror/<owner>~<repo>/...` paths and optionally registers `anima-common@v73` for Snapdragon 8 Gen 2 (Hexagon V73) forks.
- **Streaming HTTP/Range proxy (`mirror_server.py`)**: forwards `GET`, `HEAD`, and `Range` (`206 Partial Content`) requests in 256 KB chunks with path-traversal validation.
- **Resumable CLI pack downloader (`dl_pack.py`)**: downloads full packs directly from a manifest with automatic HTTP `Range` resume, retries, and strict size + SHA-256 validation.

## Quick Start

### 1. Build the rewritten catalog

```bash
python3 build_catalog.py
```

### 2. Start the local mirror server

```bash
python3 mirror_server.py --port 8787
```

Verify it is running:

```bash
curl http://127.0.0.1:8787/health
```

### 3. Point HexAnima to the local mirror

In HexAnima → Models → **Source**, enter:

```text
http://127.0.0.1:8787/
```

Keep the trailing slash. To restore the official source, clear the field or set it back to `https://huggingface.co/ayanoby/anima-npu-packs/resolve/main/`.

### Optional: Download packs directly via CLI

```bash
python3 dl_pack.py common_v73 --output ./model-packs
python3 dl_pack.py --base-url https://hf-mirror.com/owner/repo/resolve/main --output ./custom-pack
```

All commands respect the `HF_ENDPOINT` environment variable (default: `https://hf-mirror.com`). If your Android/proot environment lacks root CA certificates, pass `--insecure` explicitly.

## Running Tests

```bash
python3 -m unittest discover -v
```

The test suite runs completely offline using a local mock upstream server.

---

## 中文简介

`hexanima-mirror` 是一个零第三方依赖的 Python 工具集，用于把 [HexAnima](https://github.com/ayanoby/hexanima) 的模型目录与分片下载转发到自定义 HuggingFace 镜像（默认 `hf-mirror.com`），免改 APK、保留 App 原生 SHA-256 校验与断点续传。

- `build_catalog.py`：拉取并改写 `catalog10.json`，把绝对链接转为本地相对路径，并支持补全 V73 公共包条目。
- `mirror_server.py`：监听 `127.0.0.1:8787`，流式转发 `GET` / `HEAD` / `Range (206)` 请求，在 HexAnima 的「Source」中填入 `http://127.0.0.1:8787/` 即可使用。
- `dl_pack.py`：命令行直接按 `manifest.json` 断点续传下载并逐文件校验 SHA-256。

## Credits & License

Upstream NPU runtime, app, and model catalogs belong to [ayanoby/hexanima](https://github.com/ayanoby/hexanima) and [GrimmDev-Glitch/hexanima](https://github.com/GrimmDev-Glitch/hexanima). This repository contains only the standalone mirror tooling under the [MIT License](LICENSE).
