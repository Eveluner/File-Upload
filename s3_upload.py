#!/usr/bin/env python3
"""Upload local files to AWS S3 or an S3-compatible object store."""

import argparse
import hashlib
import hmac
import io
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


# S3 configuration. Set S3_ENDPOINT_URL to None when using AWS S3.
S3_ENDPOINT_URL = None
S3_REGION = "us-east-1"
S3_BUCKET = "your-bucket"
S3_ACCESS_KEY_ID = "YOUR_ACCESS_KEY_ID"
S3_SECRET_ACCESS_KEY = "YOUR_SECRET_ACCESS_KEY"
S3_SESSION_TOKEN = None
DESTINATION_PREFIX = "uploads"
S3_ADDRESSING_STYLE = "path"  # Choose "virtual" if required by the provider.


class S3Error(Exception):
    """An S3 request or upload failed."""


class ProgressReader:
    def __init__(self, stream, length, callback):
        self._stream = stream
        self._start = stream.tell()
        self._length = length
        self._callback = callback
        self._read = 0

    def read(self, size=-1):
        size = self._length - self._read if size < 0 else min(
            size, self._length - self._read
        )
        if size <= 0:
            return b""
        chunk = self._stream.read(size)
        self._read += len(chunk)
        if self._callback:
            self._callback(self._read, self._length)
        return chunk

    def seek(self, offset, whence=io.SEEK_SET):
        if whence != io.SEEK_SET or offset != 0:
            raise ValueError("ProgressReader only supports rewinding to the start.")
        self._stream.seek(self._start)
        self._read = 0
        return 0


class S3Client:
    MULTIPART_THRESHOLD = 64 * 1024 * 1024
    MULTIPART_CHUNK_SIZE = 16 * 1024 * 1024
    MAX_RETRIES = 5
    HASH_CHUNK_SIZE = 1024 * 1024

    def __init__(
        self,
        endpoint_url,
        region,
        access_key_id,
        secret_access_key,
        session_token=None,
        addressing_style="path",
    ):
        self.region = region
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.session_token = session_token
        self.addressing_style = addressing_style
        endpoint_url = endpoint_url or f"https://s3.{region}.amazonaws.com"
        parsed = urllib.parse.urlsplit(endpoint_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("S3_ENDPOINT_URL must be an HTTP(S) endpoint URL without credentials, query, or fragment.")
        if addressing_style not in ("path", "virtual", "auto"):
            raise ValueError("S3_ADDRESSING_STYLE must be 'path', 'virtual', or 'auto'.")
        self.scheme = parsed.scheme
        self.endpoint_host = parsed.netloc
        self.endpoint_path = parsed.path.rstrip("/")

    def _request_url(self, bucket, key, query, addressing_style):
        host = self.endpoint_host
        path_parts = [self.endpoint_path]
        if addressing_style == "virtual":
            hostname = urllib.parse.urlsplit(f"{self.scheme}://{host}").hostname
            if not hostname or ":" in hostname:
                raise ValueError("Virtual-host addressing requires a DNS endpoint hostname.")
            port = urllib.parse.urlsplit(f"{self.scheme}://{host}").port
            host = f"{bucket}.{hostname}" + (f":{port}" if port else "")
        else:
            path_parts.append(bucket)
        if key:
            path_parts.append(key)
        raw_path = "/".join(part.strip("/") for part in path_parts if part)
        encoded_path = urllib.parse.quote(
            urllib.parse.unquote("/" + raw_path), safe="/-_.~"
        )
        query_string = urllib.parse.urlencode(
            sorted(query), quote_via=urllib.parse.quote, safe="~"
        )
        url = f"{self.scheme}://{host}{encoded_path}"
        if query_string:
            url += f"?{query_string}"
        return url

    def _signed_request(
        self,
        method,
        bucket,
        key,
        query=(),
        body=b"",
        payload_hash=None,
        content_length=None,
        progress_callback=None,
    ):
        addressing_style = "path" if self.addressing_style == "auto" else self.addressing_style
        url = self._request_url(bucket, key, query, addressing_style)
        parsed_url = urllib.parse.urlsplit(url)
        is_bytes_body = isinstance(body, bytes)
        if payload_hash is None:
            if not is_bytes_body:
                raise ValueError("payload_hash is required for a streamed request body.")
            payload_hash = hashlib.sha256(body).hexdigest()
        if content_length is None and is_bytes_body:
            content_length = len(body)
        body_start = body.tell() if not is_bytes_body else None

        for attempt in range(self.MAX_RETRIES):
            if attempt and not is_bytes_body:
                body.seek(body_start)
            now = datetime.now(timezone.utc)
            amz_date = now.strftime("%Y%m%dT%H%M%SZ")
            date_stamp = now.strftime("%Y%m%d")
            headers = {
                "host": parsed_url.netloc,
                "x-amz-content-sha256": payload_hash,
                "x-amz-date": amz_date,
            }
            if self.session_token:
                headers["x-amz-security-token"] = self.session_token
            signed_headers = ";".join(sorted(headers))
            canonical_headers = "".join(
                f"{name}:{' '.join(value.strip().split())}\n"
                for name, value in sorted(headers.items())
            )
            canonical_request = "\n".join(
                (
                    method,
                    parsed_url.path or "/",
                    parsed_url.query,
                    canonical_headers,
                    signed_headers,
                    payload_hash,
                )
            )
            credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
            string_to_sign = "\n".join(
                (
                    "AWS4-HMAC-SHA256",
                    amz_date,
                    credential_scope,
                    hashlib.sha256(canonical_request.encode()).hexdigest(),
                )
            )
            signing_key = self._signing_key(date_stamp)
            signature = hmac.new(
                signing_key, string_to_sign.encode(), hashlib.sha256
            ).hexdigest()
            authorization = (
                "AWS4-HMAC-SHA256 "
                f"Credential={self.access_key_id}/{credential_scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            )
            request_headers = {**headers, "Authorization": authorization}
            request_data = body if method in ("PUT", "POST") else None
            if request_data is not None:
                if content_length is not None:
                    request_headers["Content-Length"] = str(content_length)
                if progress_callback:
                    request_data = ProgressReader(
                        io.BytesIO(body) if is_bytes_body else request_data,
                        content_length,
                        progress_callback,
                    )
            request = urllib.request.Request(
                url, data=request_data,
                headers=request_headers, method=method
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return response.read(), response.headers
            except urllib.error.HTTPError as exc:
                try:
                    error_body = exc.read().decode("utf-8", errors="replace")
                finally:
                    exc.close()
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < self.MAX_RETRIES:
                    time.sleep(min(2**attempt, 8))
                    continue
                raise S3Error(
                    f"S3 returned HTTP {exc.code} for {method} {url}: {error_body[:1000]}"
                ) from exc
            except urllib.error.URLError as exc:
                if attempt + 1 < self.MAX_RETRIES:
                    time.sleep(min(2**attempt, 8))
                    continue
                raise S3Error(f"S3 request failed for {method} {url}: {exc}") from exc

    def _signing_key(self, date_stamp):
        def sign(key, message):
            return hmac.new(key, message.encode(), hashlib.sha256).digest()

        date_key = sign(("AWS4" + self.secret_access_key).encode(), date_stamp)
        region_key = sign(date_key, self.region)
        service_key = sign(region_key, "s3")
        return sign(service_key, "aws4_request")

    @staticmethod
    def _xml_value(document, name):
        try:
            root = ET.fromstring(document)
        except ET.ParseError as exc:
            raise S3Error(f"Could not parse S3 XML response: {exc}") from exc
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] == name:
                return element.text
        raise S3Error(f"S3 response did not contain {name}.")

    def _hash_stream(self, stream, length):
        digest = hashlib.sha256()
        remaining = length
        while remaining:
            chunk = stream.read(min(self.HASH_CHUNK_SIZE, remaining))
            if not chunk:
                raise S3Error("File ended unexpectedly while calculating upload hash.")
            digest.update(chunk)
            remaining -= len(chunk)
        return digest.hexdigest()

    def upload_file(self, filename, bucket, key, progress_callback=None):
        file_size = Path(filename).stat().st_size
        if progress_callback and file_size:
            progress_callback(0, file_size)
        if file_size < self.MULTIPART_THRESHOLD:
            with open(filename, "rb") as source:
                payload_hash = self._hash_stream(source, file_size)
                source.seek(0)

                def transfer_progress(sent, _part_size):
                    if progress_callback:
                        progress_callback(sent, file_size)

                self._signed_request(
                    "PUT",
                    bucket,
                    key,
                    body=source,
                    payload_hash=payload_hash,
                    content_length=file_size,
                    progress_callback=transfer_progress if progress_callback else None,
                )
            return
        self._upload_multipart(filename, bucket, key, file_size, progress_callback)

    def _upload_multipart(self, filename, bucket, key, file_size, progress_callback):
        response, _ = self._signed_request("POST", bucket, key, query=(("uploads", ""),))
        upload_id = self._xml_value(response, "UploadId")
        parts = []
        chunk_size = max(
            self.MULTIPART_CHUNK_SIZE,
            (file_size + 9999) // 10000,
        )
        try:
            with open(filename, "rb") as source:
                part_number = 1
                offset = 0
                while offset < file_size:
                    part_length = min(chunk_size, file_size - offset)
                    source.seek(offset)
                    payload_hash = self._hash_stream(source, part_length)
                    source.seek(offset)
                    transfer_progress = None
                    if progress_callback:
                        transfer_progress = lambda sent, _part_size, part_offset=offset: (
                            progress_callback(part_offset + sent, file_size)
                        )
                    _, headers = self._signed_request(
                        "PUT",
                        bucket,
                        key,
                        query=(("partNumber", str(part_number)), ("uploadId", upload_id)),
                        body=source,
                        payload_hash=payload_hash,
                        content_length=part_length,
                        progress_callback=transfer_progress,
                    )
                    etag = headers.get("ETag")
                    if not etag:
                        raise S3Error(f"S3 did not return an ETag for part {part_number}.")
                    parts.append((part_number, etag))
                    part_number += 1
                    offset += part_length

            complete = ET.Element("CompleteMultipartUpload")
            for part_number, etag in parts:
                part = ET.SubElement(complete, "Part")
                ET.SubElement(part, "PartNumber").text = str(part_number)
                ET.SubElement(part, "ETag").text = etag
            body = ET.tostring(complete, encoding="utf-8")
            response, _ = self._signed_request(
                "POST",
                bucket,
                key,
                query=(("uploadId", upload_id),),
                body=body,
            )
            if response:
                try:
                    root = ET.fromstring(response)
                except ET.ParseError as exc:
                    raise S3Error(f"Could not parse S3 completion response: {exc}") from exc
                if root.tag.rsplit("}", 1)[-1] == "Error":
                    raise S3Error(response.decode("utf-8", errors="replace")[:1000])
        except Exception as upload_error:
            try:
                self._signed_request(
                    "DELETE", bucket, key, query=(("uploadId", upload_id),)
                )
            except Exception as abort_error:
                raise S3Error(
                    f"{upload_error}; multipart cleanup also failed: {abort_error}"
                ) from upload_error
            raise


def validate_configuration():
    required_values = {
        "S3_BUCKET": S3_BUCKET,
        "S3_ACCESS_KEY_ID": S3_ACCESS_KEY_ID,
        "S3_SECRET_ACCESS_KEY": S3_SECRET_ACCESS_KEY,
        "S3_REGION": S3_REGION,
    }
    for name, value in required_values.items():
        if not value or value.startswith("YOUR_") or value == "your-bucket":
            raise ValueError(f"Set {name} in the configuration section of this script.")


def create_s3_client():
    return S3Client(
        endpoint_url=S3_ENDPOINT_URL,
        region=S3_REGION,
        access_key_id=S3_ACCESS_KEY_ID,
        secret_access_key=S3_SECRET_ACCESS_KEY,
        session_token=S3_SESSION_TOKEN,
        addressing_style=S3_ADDRESSING_STYLE,
    )


def upload_path(client, source: Path, bucket: str, prefix: str) -> int:
    if source.is_file():
        files = [(source, source.name)]
    elif source.is_dir():
        files = [
            (path, path.relative_to(source).as_posix())
            for path in sorted(source.rglob("*"))
            if path.is_file()
        ]
    else:
        raise ValueError(f"Source is not a regular file or directory: {source}")

    clean_prefix = prefix.strip("/")
    for path, relative_key in files:
        key = str(PurePosixPath(clean_prefix, relative_key)) if clean_prefix else relative_key
        file_size = path.stat().st_size
        print(f"Uploading {path} -> s3://{bucket}/{key}")
        is_terminal = sys.stdout.isatty()
        last_rendered_percent = -1
        last_render_time = 0.0

        def show_progress(sent, total):
            nonlocal last_rendered_percent, last_render_time
            percent = 100 if total == 0 else min(100, sent * 100 // total)
            now = time.monotonic()
            if is_terminal:
                if percent != 100 and now - last_render_time < 0.2:
                    return
            elif percent != 100 and percent // 10 == last_rendered_percent // 10:
                return
            width = 24
            filled = width * percent // 100
            bar = "#" * filled + "-" * (width - filled)
            text = (
                f"[{bar}] {percent:3d}% "
                f"{format_size(sent)}/{format_size(total)}"
            )
            if is_terminal:
                print(f"\r{text}", end="", flush=True)
            else:
                print(f"Progress: {text}", flush=True)
            last_rendered_percent = percent
            last_render_time = now

        client.upload_file(str(path), bucket, key, progress_callback=show_progress)
        if file_size == 0:
            show_progress(0, 0)
        if is_terminal:
            print()
    return len(files)


def format_size(size):
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Upload a local file or directory to the configured S3 bucket."
    )
    parser.add_argument("source", help="Local file or directory to upload")
    parser.add_argument(
        "--prefix",
        default=DESTINATION_PREFIX,
        help=f"S3 destination folder/prefix (default: {DESTINATION_PREFIX!r})",
    )
    args = parser.parse_args(argv)

    try:
        validate_configuration()
        source = Path(args.source).expanduser().resolve(strict=True)
        if not source.is_file() and not source.is_dir():
            raise ValueError(f"Source is not a regular file or directory: {source}")
        client = create_s3_client()
        count = upload_path(client, source, S3_BUCKET, args.prefix)
    except (OSError, ValueError, S3Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Upload complete: {count} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
