import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SPEC = importlib.util.spec_from_file_location("local_audit", Path(__file__).resolve().parents[1] / "local_audit.py")
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


class LocalAuditTests(unittest.TestCase):
    def test_only_literal_loopback_origins_are_allowed(self):
        for value in ("http://127.0.0.1:34114", "http://[::1]:1234"):
            self.assertEqual(audit.local_url(value), value)
        for value in ("http://example.com", "http://localhost", "http://127.0.0.1@evil.example",
                      "http://127.0.0.1/?token=secret", "http://127.0.0.1/path", "file:///etc/passwd",
                      "http://127.0.0.1:0", "http://127.0.0.1:99999"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                audit.local_url(value)

    def test_failed_scan_cannot_claim_old_findings_are_resolved(self):
        old = {"scan": {"status": "findings", "findings": [{"id": "CVE-example"}]}}
        failed = {"scan": {"status": "error", "findings": []}}
        self.assertEqual(audit.compare(old, failed), {"scan": {"comparable": False}})
        clean = {"scan": {"status": "passed", "findings": []}}
        self.assertEqual(audit.compare(old, clean)["scan"]["no_longer_detected"], ["CVE-example"])

    def test_python_aliases_are_deduplicated_per_package(self):
        items = [{"id": "PYSEC-example", "aliases": ["CVE-example"], "fix_versions": ["2"], "description": ""},
                 {"id": "GHSA-example", "aliases": ["CVE-example"], "fix_versions": ["2"]}]
        rows = audit.normalize("pip-audit", {"dependencies": [{"name": "example", "version": "1", "vulns": items}]})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "example:CVE-example")

    def test_npm_transitive_entries_are_not_extra_advisories(self):
        data = {"vulnerabilities": {"wrapper": {"via": ["child"]}, "child": {"via": [
            {"url": "https://github.com/advisories/GHSA-example", "title": "example", "severity": "high", "range": "<2"}]}}}
        self.assertEqual(len(audit.normalize("npm-audit", data)), 1)

    def test_partial_scans_are_errors(self):
        for name, data in (("bandit", {"errors": [{"filename": "unreadable.py"}], "results": []}),
                           ("pip-audit", {"dependencies": [{"name": "unknown", "skip_reason": "unavailable"}]}),
                           ("npm-audit", {"error": {"code": "network"}}), ("trivy", {}), ("trivy", {"Results": []})):
            with self.subTest(name=name), self.assertRaises(ValueError):
                audit.normalize(name, data)

    def test_missing_or_failed_tool_is_not_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for command in ([str(root / "missing")], [sys.executable, "-c", "print('[]');raise SystemExit(1)"],
                            [sys.executable, "-c", "print('not JSON')"]):
                result = audit.scan("ruff", command, root)
                self.assertEqual(result["status"], "error")

    def test_findings_exit_code_is_not_a_tool_failure(self):
        data = [{"filename": "a.py", "location": {"row": 1}, "code": "F821", "message": "undefined"}]
        with tempfile.TemporaryDirectory() as directory:
            result = audit.scan("ruff", [sys.executable, "-c", f"print({json.dumps(data)!r});raise SystemExit(1)"], Path(directory))
        self.assertEqual(result["status"], "findings")

    def test_health_does_not_follow_redirects(self):
        hits = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(302 if self.path == "/ready" else 401)
                self.send_header("Location", "/redirect-target")
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = audit.health(f"http://127.0.0.1:{server.server_port}")
            self.assertEqual(result["status"], "findings")
            self.assertNotIn("/redirect-target", hits)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
