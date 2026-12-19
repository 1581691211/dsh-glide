"""Tests for loopback Host/Origin anti-DNS-rebinding guards and companion.doctor."""

import http.client
import json
import threading
import unittest

from companion.doctor import _is_windows_store_stub, run_doctor
from companion.server import CompanionServer


def _raw_http(port, method, path, headers=None, body=b""):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=bool(headers and "Host" in headers))
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        if body:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


class LoopbackHeaderSecurityTests(unittest.TestCase):
    def setUp(self):
        self.server = CompanionServer(headless=True, dry_run=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.server.request_shutdown()
        finally:
            self.thread.join(timeout=5)
            self.server.server_close()

    def test_rejects_foreign_host_and_origin_headers(self):
        status, _, body = _raw_http(
            self.server.port,
            "GET",
            "/health",
            headers={"Host": f"evil.attacker.example:{self.server.port}"},
        )
        self.assertEqual(status, 403)
        self.assertIn("Host", body["error"])

        status, _, body = _raw_http(
            self.server.port,
            "POST",
            "/status",
            headers={
                "Host": f"127.0.0.1:{self.server.port}",
                "Origin": "https://evil.example",
                "Authorization": f"Bearer {self.server.token}",
            },
            body=b"{}",
        )
        self.assertEqual(status, 403)
        self.assertIn("cross-origin", body["error"])

        status, _, body = _raw_http(
            self.server.port,
            "GET",
            "/health",
            headers={"Host": "127.0.0.1:9999"},
        )
        self.assertEqual(status, 403)
        self.assertIn("port", body["error"])

    def test_allows_valid_loopback_host_and_sets_security_headers(self):
        status, headers, body = _raw_http(
            self.server.port,
            "GET",
            "/health",
            headers={"Host": f"127.0.0.1:{self.server.port}"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        lower_headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(lower_headers.get("cache-control"), "no-store")
        self.assertEqual(lower_headers.get("x-content-type-options"), "nosniff")


class DoctorTests(unittest.TestCase):
    def test_windows_store_stub_detection(self):
        self.assertTrue(_is_windows_store_stub(r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\python.exe"))
        self.assertFalse(_is_windows_store_stub(r"C:\Python313\python.exe"))

    def test_run_doctor_returns_structured_report(self):
        report = run_doctor()
        self.assertIsInstance(report["ok"], bool)
        self.assertIsInstance(report["checks"], list)
        self.assertIsInstance(report["issues"], list)
        ids = {check["id"] for check in report["checks"]}
        self.assertTrue({"platform", "python", "pillow", "tkinter", "voice_stt"}.issubset(ids))
        self.assertTrue(report["ok"], f"Unexpected doctor failure: {report['issues']}")


if __name__ == "__main__":
    unittest.main()
