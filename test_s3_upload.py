import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import s3_upload
from s3_upload import upload_path


class FakeS3Client:
    def __init__(self):
        self.uploads = []

    def upload_file(self, filename, bucket, key, progress_callback=None):
        self.uploads.append((Path(filename).name, bucket, key))
        if progress_callback:
            progress_callback(Path(filename).stat().st_size, Path(filename).stat().st_size)


class RecordingHandler(BaseHTTPRequestHandler):
    received = None

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received = (self.path, body, self.headers)
        self.send_response(200)
        self.send_header("ETag", '"test-etag"')
        self.end_headers()

    def log_message(self, format, *args):
        pass


class MultipartRecordingHandler(RecordingHandler):
    requests = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        type(self).requests.append(("POST", query, body, self.headers))
        if "uploads" in query:
            response = b"<InitiateMultipartUploadResult><UploadId>upload-1</UploadId></InitiateMultipartUploadResult>"
        else:
            response = b"<CompleteMultipartUploadResult/>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        query = parse_qs(urlsplit(self.path).query)
        type(self).requests.append(("PUT", query, body, self.headers))
        self.send_response(200)
        self.send_header("ETag", f'"{len(body)}-etag"')
        self.end_headers()


class RetryRecordingHandler(RecordingHandler):
    attempts = 0

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).attempts += 1
        if type(self).attempts == 1:
            self.send_response(503)
            self.end_headers()
            return
        type(self).received = (self.path, body, self.headers)
        self.send_response(200)
        self.send_header("ETag", '"retry-etag"')
        self.end_headers()


class UploadPathTests(unittest.TestCase):
    def test_uploads_file_under_prefix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "report.txt"
            source.write_text("test")
            client = FakeS3Client()

            count = upload_path(client, source, "bucket", "/archive/daily/")

            self.assertEqual(count, 1)
            self.assertEqual(client.uploads, [("report.txt", "bucket", "archive/daily/report.txt")])

    def test_uploads_directory_recursively_preserving_relative_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir)
            (source / "nested").mkdir()
            (source / "root.txt").write_text("root")
            (source / "nested" / "child.txt").write_text("child")
            client = FakeS3Client()

            count = upload_path(client, source, "bucket", "archive")

            self.assertEqual(count, 2)
            self.assertEqual(
                [upload[2] for upload in client.uploads],
                ["archive/nested/child.txt", "archive/root.txt"],
            )

    def test_rejects_missing_source(self):
        client = FakeS3Client()

        with self.assertRaises(ValueError):
            upload_path(client, Path("/nonexistent/source"), "bucket", "archive")

        self.assertEqual(client.uploads, [])


class S3ConfigurationTests(unittest.TestCase):
    def test_streamed_upload_rewinds_body_for_retry(self):
        RetryRecordingHandler.attempts = 0
        RetryRecordingHandler.received = None
        server = HTTPServer(("127.0.0.1", 0), RetryRecordingHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            client = s3_upload.S3Client(
                f"http://127.0.0.1:{server.server_port}",
                "region-1",
                "access-key",
                "secret-key",
            )
            with tempfile.TemporaryDirectory() as temp_dir:
                source = Path(temp_dir) / "retry.txt"
                source.write_bytes(b"retry this streamed body")
                client.upload_file(source, "test-bucket", "retry.txt")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

        self.assertEqual(RetryRecordingHandler.attempts, 2)
        self.assertEqual(RetryRecordingHandler.received[1], b"retry this streamed body")

    def test_signed_upload_uses_configured_endpoint_and_path_style(self):
        RecordingHandler.received = None
        server = HTTPServer(("127.0.0.1", 0), RecordingHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        progress = []
        try:
            client = s3_upload.S3Client(
                f"http://127.0.0.1:{server.server_port}",
                "region-1",
                "access-key",
                "secret-key",
            )
            with tempfile.TemporaryDirectory() as temp_dir:
                source = Path(temp_dir) / "file.txt"
                source.write_bytes(b"test payload")
                with patch.object(
                    Path, "read_bytes", side_effect=AssertionError("must stream files")
                ):
                    client.upload_file(
                        source,
                        "test-bucket",
                        "folder/file.txt",
                        progress_callback=lambda sent, total: progress.append((sent, total)),
                    )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

        request_path, body, headers = RecordingHandler.received
        self.assertEqual(request_path, "/test-bucket/folder/file.txt")
        self.assertEqual(body, b"test payload")
        self.assertEqual(
            headers["x-amz-content-sha256"],
            hashlib.sha256(b"test payload").hexdigest(),
        )
        self.assertTrue(headers["Authorization"].startswith("AWS4-HMAC-SHA256 "))
        self.assertEqual(progress[-1], (len(body), len(body)))
        self.assertEqual(progress, sorted(progress))

    def test_large_file_uses_signed_multipart_requests(self):
        MultipartRecordingHandler.requests = []
        server = HTTPServer(("127.0.0.1", 0), MultipartRecordingHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        progress = []
        try:
            client = s3_upload.S3Client(
                f"http://127.0.0.1:{server.server_port}",
                "region-1",
                "access-key",
                "secret-key",
            )
            client.MULTIPART_THRESHOLD = 4
            client.MULTIPART_CHUNK_SIZE = 4
            with tempfile.TemporaryDirectory() as temp_dir:
                source = Path(temp_dir) / "large.bin"
                source.write_bytes(b"0123456789")
                with patch.object(
                    Path, "read_bytes", side_effect=AssertionError("must stream files")
                ):
                    client.upload_file(
                        source,
                        "test-bucket",
                        "large.bin",
                        progress_callback=lambda sent, total: progress.append((sent, total)),
                    )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

        methods = [request[0] for request in MultipartRecordingHandler.requests]
        self.assertEqual(methods, ["POST", "PUT", "PUT", "PUT", "POST"])
        part_requests = [
            request for request in MultipartRecordingHandler.requests
            if request[0] == "PUT"
        ]
        self.assertEqual([len(request[2]) for request in part_requests], [4, 4, 2])
        self.assertTrue(
            all(request[3]["Authorization"].startswith("AWS4-HMAC-SHA256 ") for request in MultipartRecordingHandler.requests)
        )
        completion_body = MultipartRecordingHandler.requests[-1][2]
        self.assertEqual(
            ET.fromstring(completion_body).tag,
            "CompleteMultipartUpload",
        )
        self.assertEqual(progress[-1], (10, 10))
        self.assertEqual(progress, sorted(progress))


if __name__ == "__main__":
    unittest.main()
