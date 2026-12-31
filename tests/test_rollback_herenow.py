"""Offline tests for guarded here.now rollback and proxy verification."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from urllib import error

ROOT = Path(__file__).resolve().parents[1]
ROLLBACK = runpy.run_path(str(ROOT / "scripts/rollback_herenow.py"))

SLUG = "liminal-sketch-vv8r"
EXPECTED = "01CURRENTVERSION00000000000"
TARGET = "01TARGETVERSION000000000000"
BASE = "https://here.now/api/v1/publish/" + SLUG
PROXY = b'{"version": 1, "routes": []}\n'


class FakeResponse(io.BytesIO):
    def __init__(self, raw, url, headers=None):
        super().__init__(raw)
        self.status = 200
        self._url = url
        self.headers = headers or {}

    def geturl(self):
        return self._url


class FakeHereNow:
    def __init__(self):
        self.metadata = {
            "slug": SLUG,
            "currentVersionId": EXPECTED,
            "pendingVersionId": None,
        }
        self.versions = {
            "slug": SLUG,
            "currentVersionId": EXPECTED,
            "versions": [
                {"versionId": EXPECTED, "createdAt": "2026-12-28T00:00:00Z",
                 "source": "publish-finalize", "restoredFromVersionId": None,
                 "current": True},
                {"versionId": TARGET, "createdAt": "2026-12-27T00:00:00Z",
                 "source": "publish-finalize", "restoredFromVersionId": None,
                 "current": False},
            ],
        }
        self.proxy_bytes = PROXY
        self.proxy_version = TARGET
        self.restore_overrides = {}
        self.metadata_error = None
        self.requests = []
        self.restored = []

    def _json(self, value, req):
        return FakeResponse(json.dumps(value).encode(), req.full_url,
                            {"Content-Type": "application/json"})

    def open(self, req, timeout):
        assert timeout == 30
        method = req.get_method()
        url = req.full_url
        assert url.startswith(BASE + "/") or url == BASE
        suffix = url[len(BASE):]
        headers = {name.lower(): value for name, value in req.header_items()}
        self.requests.append({"method": method, "suffix": suffix,
                              "headers": headers, "body": req.data})
        if method == "GET" and suffix == "":
            if self.metadata_error is not None:
                raise self.metadata_error
            return self._json(self.metadata, req)
        if method == "GET" and suffix == "/versions":
            return self._json(self.versions, req)
        if method == "POST" and suffix.startswith("/versions/") and suffix.endswith("/restore"):
            version = suffix[len("/versions/"):-len("/restore")]
            self.restored.append(version)
            value = self.restore_overrides.get(version, {
                "success": True,
                "slug": SLUG,
                "siteUrl": "https://player.ottplay.here.now/",
                "currentVersionId": version,
            })
            return self._json(value, req)
        if method == "GET" and suffix == "/files/.herenow/proxy.json":
            return FakeResponse(self.proxy_bytes, url,
                                {"X-HereNow-Version": self.proxy_version})
        raise AssertionError("Unexpected request: " + method + " " + suffix)


class RollbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.proxy = self.root / "proxy.json"
        self.proxy.write_bytes(PROXY)
        self.fake = FakeHereNow()

    def args(self, *extra):
        return [
            "--slug", SLUG,
            "--workspace", "ottplay",
            "--expected-version", EXPECTED,
            "--target-version", TARGET,
            "--proxy", str(self.proxy),
            *extra,
        ]

    def invoke(self, *extra, key="offline-test-key"):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"HERENOW_API_KEY": key}):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = ROLLBACK["main"](self.args(*extra), opener=self.fake)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_dry_run_validates_target_without_mutating(self):
        code, stdout, stderr = self.invoke()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        self.assertFalse(result["applied"])
        self.assertEqual(result["targetVersionId"], TARGET)
        self.assertEqual(result["targetSource"], "publish-finalize")
        self.assertEqual(result["proxySha256"], hashlib.sha256(PROXY).hexdigest())
        self.assertEqual([(item["method"], item["suffix"]) for item in self.fake.requests],
                         [("GET", ""), ("GET", "/versions")])
        self.assertEqual(self.fake.restored, [])
        headers = self.fake.requests[0]["headers"]
        self.assertEqual(headers["authorization"], "Bearer offline-test-key")
        self.assertEqual(headers["x-herenow-account"], "ottplay")
        self.assertEqual(headers["x-herenow-client"], "ottplay-web-vitrine/rollback-herenow")
        self.assertNotIn("offline-test-key", stdout)

    def test_apply_restores_target_and_verifies_live_proxy(self):
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        self.assertTrue(result["applied"])
        self.assertEqual(result["verifiedProxySha256"], hashlib.sha256(PROXY).hexdigest())
        self.assertEqual(self.fake.restored, [TARGET])
        self.assertEqual([(item["method"], item["suffix"]) for item in self.fake.requests], [
            ("GET", ""),
            ("GET", "/versions"),
            ("POST", "/versions/" + TARGET + "/restore"),
            ("GET", "/files/.herenow/proxy.json"),
        ])
        self.assertIsNone(self.fake.requests[2]["body"])
        proxy_headers = self.fake.requests[3]["headers"]
        self.assertEqual(proxy_headers["authorization"], "Bearer offline-test-key")
        self.assertEqual(proxy_headers["x-herenow-account"], "ottplay")
        self.assertNotIn("offline-test-key", stdout + stderr)

    def test_restore_event_missing_and_duplicate_targets_are_rejected(self):
        def restore_event(value):
            value["versions"][1]["restoredFromVersionId"] = EXPECTED

        def missing_target(value):
            value["versions"] = value["versions"][:1]

        def duplicate_target(value):
            value["versions"].append(dict(value["versions"][1]))

        cases = (
            (restore_event, "restore event"),
            (missing_target, "not in retained"),
            (duplicate_target, "duplicate"),
        )
        for mutate, message in cases:
            with self.subTest(message=message):
                self.fake = FakeHereNow()
                mutate(self.fake.versions)
                code, stdout, stderr = self.invoke("--apply")
                self.assertEqual(code, 1)
                self.assertEqual(stdout, "")
                self.assertIn(message, stderr)
                self.assertEqual(self.fake.restored, [])

    def test_preflight_rejects_metadata_drift_pending_and_wrong_slug(self):
        cases = (
            ({"currentVersionId": TARGET}, "current version changed"),
            ({"pendingVersionId": "pending-version"}, "pending publication"),
            ({"slug": "other-site"}, "different site"),
        )
        for change, message in cases:
            with self.subTest(message=message):
                self.fake = FakeHereNow()
                self.fake.metadata.update(change)
                code, stdout, stderr = self.invoke("--apply")
                self.assertEqual(code, 1)
                self.assertEqual(stdout, "")
                self.assertIn(message, stderr)
                self.assertEqual(self.fake.restored, [])
        self.fake = FakeHereNow()
        del self.fake.metadata["pendingVersionId"]
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertIn("pending publication", stderr)
        self.assertEqual(self.fake.restored, [])

    def test_proxy_mismatch_automatically_restores_original_version(self):
        self.fake.proxy_bytes = b"unexpected live proxy bytes"
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("original version " + EXPECTED + " restored automatically", stderr)
        self.assertEqual(self.fake.restored, [TARGET, EXPECTED])
        self.assertEqual([(item["method"], item["suffix"]) for item in self.fake.requests], [
            ("GET", ""),
            ("GET", "/versions"),
            ("POST", "/versions/" + TARGET + "/restore"),
            ("GET", "/files/.herenow/proxy.json"),
            ("POST", "/versions/" + EXPECTED + "/restore"),
        ])

    def test_proxy_version_mismatch_also_restores_original_version(self):
        self.fake.proxy_version = EXPECTED
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("restored automatically", stderr)
        self.assertEqual(self.fake.restored, [TARGET, EXPECTED])

    def test_failed_automatic_restore_is_reported_safely(self):
        self.fake.proxy_bytes = b"unexpected live proxy bytes"
        self.fake.restore_overrides[EXPECTED] = {
            "success": False, "slug": SLUG,
            "siteUrl": "https://player.ottplay.here.now/",
            "currentVersionId": EXPECTED,
        }
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("automatic restore of " + EXPECTED + " failed", stderr)
        self.assertNotIn("offline-test-key", stderr)
        self.assertNotIn("unexpected live proxy", stderr)
        self.assertEqual(self.fake.restored, [TARGET, EXPECTED])

    def test_restore_response_must_report_target_current(self):
        self.fake.restore_overrides[TARGET] = {
            "success": True, "slug": SLUG,
            "siteUrl": "https://player.ottplay.here.now/",
            "currentVersionId": EXPECTED,
        }
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("did not report the target as current", stderr)
        self.assertEqual([item["method"] for item in self.fake.requests], ["GET", "GET", "POST"])

    def test_http_failure_hides_response_body_and_credentials(self):
        body = io.BytesIO(b"private response body")
        self.fake.metadata_error = error.HTTPError(BASE, 409, "conflict", {}, body)
        code, stdout, stderr = self.invoke("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("HTTP 409", stderr)
        self.assertNotIn("private response body", stderr)
        self.assertNotIn("offline-test-key", stderr)
        self.assertEqual(self.fake.restored, [])

    def test_invalid_arguments_and_proxy_file_fail_before_network(self):
        missing_proxy = str(self.root / "missing.json")
        cases = (
            (["--slug", "bad/slug", "--expected-version", EXPECTED,
              "--target-version", TARGET, "--proxy", str(self.proxy)], "Invalid here.now slug"),
            (["--slug", SLUG, "--workspace", "bad account", "--expected-version", EXPECTED,
              "--target-version", TARGET, "--proxy", str(self.proxy)], "Invalid here.now workspace"),
            (["--slug", SLUG, "--expected-version", EXPECTED,
              "--target-version", EXPECTED, "--proxy", str(self.proxy)], "must differ"),
            (["--slug", SLUG, "--expected-version", EXPECTED,
              "--target-version", TARGET, "--proxy", missing_proxy], "Reviewed proxy manifest"),
        )
        for args, message in cases:
            with self.subTest(message=message):
                self.fake = FakeHereNow()
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.dict(os.environ, {"HERENOW_API_KEY": "offline-test-key"}):
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        code = ROLLBACK["main"](args, opener=self.fake)
                self.assertEqual(code, 1)
                self.assertIn(message, stderr.getvalue())
                self.assertEqual(self.fake.requests, [])

    def test_missing_credentials_is_rejected_before_network(self):
        env = {key: value for key, value in os.environ.items() if key != "HERENOW_API_KEY"}
        env["HOME"] = str(self.root)
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ROLLBACK["RollbackError"], "credentials"):
                ROLLBACK["load_credentials"]()
        credentials = self.root / ".herenow/credentials"
        credentials.parent.mkdir()
        credentials.write_text("  file-key-value\n", encoding="utf-8")
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(ROLLBACK["load_credentials"](), "file-key-value")


if __name__ == "__main__":
    unittest.main()
