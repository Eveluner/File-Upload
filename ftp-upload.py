#!/usr/bin/env python3
"""Upload files and directories to an FTP or explicit-FTPS server."""

import argparse
import ftplib
import os
import ssl
import sys
import time
from pathlib import Path, PurePosixPath


FTP_HOST = os.getenv("FTP_HOST", "")
FTP_PORT = 21
FTP_USER = os.getenv("FTP_USER", "")
FTP_PASS = os.getenv("FTP_PASS", "")
FTP_TLS = os.getenv("FTP_TLS", "").lower() in ("1", "true", "yes")
TIMEOUT = 3600
MAX_RETRIES = 3
BLOCK_SIZE = 256 * 1024


def format_size(size):
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"


def validate_configuration(host, port, username, password):
    if not host or any(ord(char) < 33 or ord(char) == 127 for char in host):
        raise ValueError("Set FTP_HOST to a valid hostname or IP address.")
    if not 1 <= port <= 65535:
        raise ValueError("FTP_PORT must be between 1 and 65535.")
    if not username or not password:
        raise ValueError("Set FTP_USER and FTP_PASS environment variables.")


def remote_parts(prefix, remote_name):
    combined = PurePosixPath(prefix.strip("/"), remote_name)
    parts = combined.parts
    if not parts or combined.is_absolute() or any(
        part in ("", ".", "..")
        or any(ord(char) < 32 or ord(char) == 127 for char in part)
        for part in parts
    ):
        raise ValueError("Remote path contains an invalid path component.")
    return parts


def ensure_remote_directory(ftp, parts):
    for part in parts:
        try:
            ftp.cwd(part)
        except ftplib.error_perm:
            try:
                ftp.mkd(part)
            except ftplib.error_perm:
                # The directory may already exist but reject MKD.
                ftp.cwd(part)
            else:
                ftp.cwd(part)


def upload_file(
    filepath,
    host=None,
    port=None,
    username=None,
    password=None,
    use_tls=None,
    timeout=TIMEOUT,
    prefix="",
    remote_name=None,
):
    path = Path(filepath).expanduser().resolve()
    if not path.is_file():
        print(f"[错误] 文件不存在：{path}")
        return False

    host = host if host is not None else FTP_HOST
    port = port if port is not None else FTP_PORT
    username = username if username is not None else FTP_USER
    password = password if password is not None else FTP_PASS
    use_tls = use_tls if use_tls is not None else FTP_TLS

    try:
        validate_configuration(host, port, username, password)
        remote_name = remote_name if remote_name is not None else path.name
        parts = remote_parts(prefix, remote_name)
    except ValueError as exc:
        print(f"[配置或路径错误] {exc}")
        return False

    try:
        file_size = path.stat().st_size
    except OSError as exc:
        print(f"[文件或系统错误] {exc}")
        return False
    print(f"\n[上传] {path.name} -> {'/'.join(parts)}")
    print(f"[大小] {format_size(file_size)}")

    for attempt in range(MAX_RETRIES):
        try:
            if use_tls:
                ftp = ftplib.FTP_TLS(
                    context=ssl.create_default_context(),
                    timeout=timeout,
                )
            else:
                ftp = ftplib.FTP(timeout=timeout)
            with ftp:
                ftp.encoding = "utf-8"
                ftp.connect(host, port)
                ftp.login(username, password)
                if use_tls:
                    ftp.prot_p()
                ensure_remote_directory(ftp, parts[:-1])
                with path.open("rb") as source:
                    ftp.storbinary(
                        f"STOR {parts[-1]}",
                        source,
                        blocksize=BLOCK_SIZE,
                    )
            print("[成功] FTP 上传完成")
            return True
        except (ftplib.error_temp, OSError, EOFError) as exc:
            if attempt + 1 < MAX_RETRIES:
                delay = min(2**attempt, 8)
                print(f"[重试] FTP 暂时错误：{exc}，{delay} 秒后重试")
                time.sleep(delay)
                continue
            print(f"[FTP错误] {exc}")
            return False
        except ftplib.all_errors as exc:
            print(f"[FTP错误] {exc}")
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
        description=(
            "上传本地文件或目录到 FTP。使用 FTPS 时请设置 FTP_TLS=1；"
            "凭据通过 FTP_USER 和 FTP_PASS 环境变量传入。"
        ),
    )
    parser.add_argument("paths", nargs="+", help="要上传的本地文件或目录")
    parser.add_argument(
        "--host",
        default=FTP_HOST,
        help="FTP 主机名（默认读取 FTP_HOST）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=os.getenv("FTP_PORT", str(FTP_PORT)),
        help="FTP 端口（默认读取 FTP_PORT，缺省为 21）",
    )
    parser.add_argument(
        "--prefix",
        default="",
        help="远程目标目录前缀，例如 uploads/2026",
    )
    parser.add_argument(
        "--tls",
        action="store_true",
        default=FTP_TLS,
        help="使用显式 FTPS 加密控制和数据连接",
    )
    args = parser.parse_args(argv)

    try:
        validate_configuration(args.host, args.port, FTP_USER, FTP_PASS)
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
                host=args.host,
                port=args.port,
                use_tls=args.tls,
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
