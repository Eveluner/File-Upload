#!/usr/bin/env python3
"""Upload files and directories to a WebDAV server."""

import argparse
import base64
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath


WEBDAV_URL = os.getenv("WEBDAV_URL", "https://pan.surtr.de/dav")
WEBDAV_USER = os.getenv("WEBDAV_USER", "")
WEBDAV_PASS = os.getenv("WEBDAV_PASS", "")
TIMEOUT = 3600
MAX_RETRIES = 3


def format_size(size):
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"


def validate_configuration(url, username, password):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("WEBDAV_URL must be a valid HTTP(S) URL.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("WEBDAV_URL must not contain credentials, query, or fragment.")
    if not username or not password:
        raise ValueError("Set WEBDAV_USER and WEBDAV_PASS environment variables.")


def build_upload_url(base_url, remote_name):
    base = base_url.rstrip("/") + "/"
    parts = [
        urllib.parse.quote(part, safe="")
        for part in remote_name.strip("/").split("/")
    ]
    return base + "/".join(part for part in parts if part)


def upload_file(
    filepath,
    url=None,
    username=None,
    password=None,
    timeout=TIMEOUT,
    prefix="",
    remote_name=None,
):
    path = Path(filepath).expanduser().resolve()
    if not path.is_file():
        print(f"[错误] 文件不存在：{path}")
        return False

    base_url = url or WEBDAV_URL
    username = username if username is not None else WEBDAV_USER
    password = password if password is not None else WEBDAV_PASS

    try:
        validate_configuration(base_url, username, password)
    except ValueError as exc:
        print(f"[配置错误] {exc}")
        return False

    file_size = path.stat().st_size
    clean_prefix = prefix.strip("/")
    if remote_name is None:
        remote_name = path.name
    remote_name = (
        str(PurePosixPath(clean_prefix, remote_name))
        if clean_prefix
        else remote_name
    )
    upload_url = build_upload_url(base_url, remote_name)

    credentials = f"{username}:{password}".encode("utf-8")
    auth = base64.b64encode(credentials).decode("ascii")
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type": "application/octet-stream",
        "Content-Length": str(file_size),
    }

    print(f"\n[上传] {path.name} -> {remote_name}")
    print(f"[大小] {format_size(file_size)}")

    with path.open("rb") as source:
        for attempt in range(MAX_RETRIES):
            source.seek(0)
            request = urllib.request.Request(
                upload_url,
                data=source,
                headers=headers,
                method="PUT",
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    status = response.status
                    if 200 <= status < 300:
                        print(f"[成功] HTTP {status}")
                        return True
                    print(f"[失败] HTTP {status}")
                    return False
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read().decode("utf-8", errors="replace")[:500]
                finally:
                    exc.close()
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < MAX_RETRIES:
                    delay = min(2**attempt, 8)
                    print(f"[重试] HTTP {exc.code}，{delay} 秒后重试")
                    time.sleep(delay)
                    continue
                print(f"[HTTP错误] {exc.code}: {exc.reason}")
                if body:
                    print(body)
                return False
            except urllib.error.URLError as exc:
                if attempt + 1 < MAX_RETRIES:
                    delay = min(2**attempt, 8)
                    print(f"[重试] 网络错误：{exc.reason}，{delay} 秒后重试")
                    time.sleep(delay)
                    continue
                print(f"[连接错误] {exc.reason}")
                return False
            except TimeoutError:
                if attempt + 1 < MAX_RETRIES:
                    delay = min(2**attempt, 8)
                    print(f"[重试] 上传超时，{delay} 秒后重试")
                    time.sleep(delay)
                    continue
                print("[错误] 上传超时")
                return False
            except OSError as exc:
                print(f"[文件或系统错误] {exc}")
                return False

    return False


def collect_files(source):
    if source.is_file():
        return [(source, source.name)]
    if source.is_dir():
        return [
            (path, path.relative_to(source).as_posix())
            for path in sorted(source.rglob("*"))
            if path.is_file()
        ]
    raise ValueError(f"源路径不是文件或目录：{source}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="上传本地文件或目录到 WebDAV。凭据通过 WEBDAV_USER 和 WEBDAV_PASS 环境变量传入。",
    )
    parser.add_argument("paths", nargs="+", help="要上传的本地文件或目录")
    parser.add_argument(
        "--url",
        default=WEBDAV_URL,
        help="WebDAV 地址（默认读取 WEBDAV_URL）",
    )
    parser.add_argument(
        "--prefix",
        default="",
        help="远程目标目录前缀，例如 uploads/2026",
    )
    args = parser.parse_args(argv)

    try:
        validate_configuration(args.url, WEBDAV_USER, WEBDAV_PASS)
    except ValueError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 1

    success = 0
    total = 0

    for raw_path in args.paths:
        try:
            source = Path(raw_path).expanduser().resolve(strict=True)
            files = collect_files(source)
        except (OSError, ValueError) as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            total += 1
            continue

        for path, remote_name in files:
            total += 1
            if upload_file(
                path,
                url=args.url,
                prefix=args.prefix,
                remote_name=remote_name,
            ):
                success += 1

    print("\n========== 上传统计 ==========")
    print(f"文件总数：{total}")
    print(f"上传成功：{success}")
    print(f"上传失败：{total - success}")
    print("==============================")
    return 0 if success == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
