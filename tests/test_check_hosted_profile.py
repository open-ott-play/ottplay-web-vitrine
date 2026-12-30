"""Offline checks for the live hosted profile and artwork route probe."""
from email.message import Message
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import swop as SWOP

SPEC = importlib.util.spec_from_file_location(
    "hosted_profile_probe", ROOT / "scripts/check-hosted-profile.py")
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)

PNG = b"\x89PNG\r\n\x1a\n" + b"logo" * 8
RAW_INDEX = (
    b'<!doctype html><html><head><script src="/js/runtime-polyfills.js?v=abc"></script>'
    b"</head><body></body></html>"
)


class Response:
    def __init__(self, body, *, status=200, url=None,
                 content_type="text/html; charset=utf-8"):
        self.body = body
        self.status = status
        self.url = url
        self.headers = Message()
        if content_type is not None:
            self.headers["Content-Type"] = content_type

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def geturl(self):
        return self.url

    def read(self, limit):
        return self.body[:limit]


class HostedProfileProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / "dist"
        self.stage.mkdir()
        (self.stage / "index.html").write_text(
            '<!doctype html><html><head><script src="/player-loader.js"></script>'
            "</head><body></body></html>")
        runtime = self.stage / "dist/player.js"
        runtime.parent.mkdir()
        runtime.write_text(
            'window.__OTTPLAY_HOSTED_PROTOCOL__="hosted-profile-v1"; '
            'var protocol="ottplay.swop.v2"; window.__OTT_CONTROL_DISCOVERY_VERSION__=1; '
            "window.__OTT_HOSTED_EPG_SERVER_VERSION__=1; "
            "window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;")
        for relative in SWOP.REQUIRED_RUNTIME_ASSETS:
            asset = self.stage / relative
            asset.parent.mkdir(parents=True, exist_ok=True)
            if relative == SWOP.CONTROL_RUNTIME_PATH:
                asset.write_bytes(b"window.__OTT_CONTROL_TRANSPORT_VERSION__=1;\n")
            elif relative == Path("hosted/epg-worker.js"):
                asset.write_bytes(SWOP.WORKER_HEADER + b"self.onmessage = function () {};\n")
            else:
                asset.write_bytes(b"/* runtime-fixture */\n")
        SWOP.stage_swop(self.stage, ROOT / "static")
        self.hosted = (self.stage / "local/hosted.js").read_bytes()
        self.control = (self.stage / SWOP.CONTROL_RUNTIME_PATH).read_bytes()
        self.discovery = (self.stage / SWOP.CONTROL_DISCOVERY_PATH).read_bytes()
        self.index = (self.stage / "index.html").read_text()
        self.artwork_path = SWOP.ARTWORK_ROUTE_PATH + SWOP.ARTWORK_PROBE_FILE
        self.match = json.dumps({
            "version": 1, "source": "epg-one", "generation": "g1",
            "fetchedAt": 1, "stale": False,
            "mappings": {"ren-hd": {"channelId": "c1", "shift": 0}},
        }).encode()
        self.programmes = json.dumps({
            "version": 1, "source": "epg-one", "generation": "g1",
            "rows": [{"time": 1, "time_to": 2, "name": "x", "descr": ""}],
        }).encode()

    def routes(self):
        index = self.index.replace(
            "</head>",
            '<meta property="og:title" content="OttPlay FOSS" /></head>', 1)
        return {
            "/": (index.encode(), "text/html; charset=utf-8", 200),
            "/local/hosted.js": (self.hosted, "text/javascript; charset=utf-8", 200),
            "/dist/control-transport.js": (self.control, "text/javascript; charset=utf-8", 200),
            "/" + SWOP.CONTROL_DISCOVERY_PATH.as_posix(): (
                self.discovery, "application/json; charset=utf-8", 200),
            "/epg/v1/match": (self.match, "application/json; charset=utf-8", 200),
            "/epg/v1/programmes": (self.programmes, "application/json; charset=utf-8", 200),
            self.artwork_path: (PNG, "image/png", 200),
        }

    def opener(self, routes, requests=None):
        def open_url(request, timeout=None):
            path = urlsplit(request.full_url).path
            if requests is not None:
                requests.append((request.get_method(), path, request.full_url))
            if path not in routes:
                raise AssertionError("Unexpected live request: " + path)
            body, content_type, status = routes[path]
            return Response(body, status=status, url=request.full_url,
                            content_type=content_type)
        return open_url

    def reject(self, routes, reason, stage=None):
        with self.assertRaises(PROBE.ProbeError) as caught:
            PROBE.check(stage, open_url=self.opener(routes))
        self.assertEqual(caught.exception.diagnostic["reason"], reason)
        return caught.exception

    def test_staged_and_structural_modes_verify_the_live_profile(self):
        for stage, mode in ((self.stage, "staged"), (None, "live")):
            with self.subTest(mode=mode):
                requests = []
                result = PROBE.check(stage, open_url=self.opener(self.routes(), requests))
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["mode"], mode)
                self.assertEqual(result["origin"], "https://player.ottplay.here.now")
                self.assertEqual(result["hosted_profile_sha256"],
                                 hashlib.sha256(self.hosted).hexdigest())
                self.assertEqual(result["control_runtime_sha256"],
                                 hashlib.sha256(self.control).hexdigest())
                self.assertEqual(result["epg"], {"generation": "g1", "programmes": 1})
                self.assertEqual(result["artwork"], {"path": self.artwork_path, "bytes": len(PNG)})
                self.assertEqual([path for _, path, _ in requests], [
                    "/", "/local/hosted.js", "/dist/control-transport.js",
                    "/" + SWOP.CONTROL_DISCOVERY_PATH.as_posix(),
                    "/epg/v1/match", "/epg/v1/programmes", self.artwork_path,
                ])
                self.assertEqual(requests[4][0], "POST")

    def test_raw_release_index_without_the_hosted_bootstrap_is_rejected(self):
        routes = self.routes()
        routes["/"] = (RAW_INDEX, "text/html; charset=utf-8", 200)
        self.reject(routes, "missing_hosted_bootstrap")
        routes = self.routes()
        routes["/"] = (self.index.replace(
            SWOP.bootstrap_tag(self.hosted.decode()),
            '<script async src="/local/hosted.js?v=' + hashlib.sha256(self.hosted).hexdigest()
            + '"></script>').encode(), "text/html; charset=utf-8", 200)
        self.reject(routes, "missing_hosted_bootstrap")
        routes = self.routes()
        routes["/"] = (self.index.replace(
            SWOP.control_bootstrap_tag(self.stage), "").encode(),
            "text/html; charset=utf-8", 200)
        self.reject(routes, "missing_control_bootstrap")

    def test_spa_fallback_for_profile_and_routes_is_rejected(self):
        routes = self.routes()
        routes["/local/hosted.js"] = (RAW_INDEX, "text/html; charset=utf-8", 200)
        self.reject(routes, "unexpected_content_type")
        for path, media in (("/epg/v1/match", "text/html; charset=utf-8"),
                            ("/epg/v1/programmes", "text/html; charset=utf-8"),
                            (self.artwork_path, "text/html; charset=utf-8"),
                            ("/" + SWOP.CONTROL_DISCOVERY_PATH.as_posix(),
                             "text/html; charset=utf-8")):
            with self.subTest(path=path):
                routes = self.routes()
                routes[path] = (RAW_INDEX, media, 200)
                self.reject(routes, "unexpected_content_type")

    def test_live_profile_must_match_the_reviewed_artwork_and_epg_profile(self):
        routes = self.routes()
        config = SWOP.HOSTED_CONFIG
        changed = json.loads(json.dumps(config))
        changed["artwork"]["routes"][0]["upstream"] = "http://attacker.example/logos/"
        script = ("window.__OTTPLAY_HOSTED__ = " + json.dumps(changed, indent=2) + ";\n"
                  + SWOP.CONTROL_DISCOVERY_SCRIPT).encode()
        routes["/local/hosted.js"] = (script, "text/javascript; charset=utf-8", 200)
        routes["/"] = (self.index.replace(
            SWOP.bootstrap_tag(self.hosted.decode()),
            SWOP.bootstrap_tag(script.decode())).encode(),
            "text/html; charset=utf-8", 200)
        self.reject(routes, "hosted_profile_mismatch")
        routes = self.routes()
        routes["/"] = (self.index.replace(
            SWOP.bootstrap_tag(self.hosted.decode()),
            '<script src="/local/hosted.js?v=' + "0" * 64 + '"></script>').encode(),
            "text/html; charset=utf-8", 200)
        self.reject(routes, "hosted_profile_hash_mismatch")
        routes = self.routes()
        routes["/"] = (self.index.replace(
            SWOP.bootstrap_tag(self.hosted.decode()),
            '<script src="/local/hosted.js?v=' + "0" * 64 + '"></script>').encode(),
            "text/html; charset=utf-8", 200)
        self.reject(routes, "hosted_bootstrap_mismatch", stage=self.stage)

    def test_control_runtime_and_discovery_are_bound_to_the_live_bootstrap(self):
        routes = self.routes()
        control = b"window.__OTT_CONTROL_TRANSPORT_VERSION__=2;\n"
        routes["/dist/control-transport.js"] = (
            control, "text/javascript; charset=utf-8", 200)
        routes["/"] = (self.index.replace(
            SWOP.control_bootstrap_tag(self.stage),
            '<script src="/dist/control-transport.js?v='
            + hashlib.sha256(control).hexdigest() + '"></script>').encode(),
            "text/html; charset=utf-8", 200)
        self.reject(routes, "invalid_control_runtime")
        routes = self.routes()
        routes["/" + SWOP.CONTROL_DISCOVERY_PATH.as_posix()] = (
            self.discovery + b" ", "application/json; charset=utf-8", 200)
        self.reject(routes, "control_discovery_mismatch")
        routes = self.routes()
        routes[self.artwork_path] = (b"<html>player</html>", "image/png", 200)
        self.reject(routes, "invalid_artwork_response")
        routes = self.routes()
        routes[self.artwork_path] = (b"", "image/png", 404)
        error = self.reject(routes, "http_status")
        self.assertEqual(error.diagnostic["http_status"], 404)

    def test_redirect_and_wrong_final_url_are_rejected(self):
        routes = self.routes()
        routes["/"] = (self.index.encode(), "text/html; charset=utf-8", 302)
        self.reject(routes, "redirect_rejected")

        def redirected(request, timeout=None):
            return Response(self.index.encode(), url="https://attacker.example/",
                            content_type="text/html; charset=utf-8")
        with self.assertRaises(PROBE.ProbeError) as caught:
            PROBE.check(self.stage, open_url=redirected)
        self.assertEqual(caught.exception.diagnostic["reason"], "redirect_rejected")


if __name__ == "__main__":
    unittest.main()
