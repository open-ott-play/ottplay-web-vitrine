"""Regression checks for here.now profile staging and fixed backend routes."""
import copy
import hashlib
import json
import posixpath
import re
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SWOP = runpy.run_path(str(ROOT / "scripts/swop.py"))
verify_swop = SWOP["verify_swop"]
stage_swop = SWOP["stage_swop"]
verify_swop_runtime = SWOP["verify_swop_runtime"]


class SwopPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "static"
        for relative in ("local/swop.json", "local/hosted.js", ".herenow/proxy.json", ".herenow/data.json",
                         SWOP["CONTROL_DISCOVERY_PATH"].as_posix()):
            destination = self.source / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "static" / relative, destination)
        self.target = self.root / "dist"
        self.target.mkdir()
        (self.target / "index.html").write_text('<!doctype html><html><head><script src="/player-loader.js"></script></head></html>')

    def runtime(self, script='window.__OTTPLAY_HOSTED_PROTOCOL__="hosted-profile-v1"; var protocol="ottplay.swop.v2"; window.__OTT_CONTROL_DISCOVERY_VERSION__=1; window.__OTT_HOSTED_EPG_SERVER_VERSION__=1; window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;'):
        runtime = self.target / "dist/player.js"
        runtime.parent.mkdir(exist_ok=True)
        runtime.write_text(script)
        for relative in SWOP["REQUIRED_RUNTIME_ASSETS"]:
            asset = self.target / relative
            asset.parent.mkdir(parents=True, exist_ok=True)
            if relative == SWOP["CONTROL_RUNTIME_PATH"]:
                asset.write_bytes(b"window.__OTT_CONTROL_TRANSPORT_VERSION__ = 1;\n")
            else:
                asset.write_bytes(SWOP["WORKER_HEADER"] + b"self.onmessage = function () {};\n" if relative == Path("hosted/epg-worker.js") else b"/* runtime-fixture */\n")
        return runtime

    def profile(self, target=None):
        script = re.sub(r"[ \t]*// NOSONAR[^\n]*", "",
                        ((target or self.target) / "local/hosted.js").read_text())
        prefix = "window.__OTTPLAY_HOSTED__ = "
        self.assertTrue(script.startswith(prefix))
        config, end = json.JSONDecoder(object_pairs_hook=SWOP["_unique_object"]).raw_decode(script, len(prefix))
        self.assertEqual(script[end:], ";\n" + SWOP["CONTROL_DISCOVERY_SCRIPT"])
        return config

    def graph(self, target=None):
        target = target or self.target
        worker = target / self.profile(target)["epg"]["workerUrl"].lstrip("/")
        return worker.parent.parent

    def test_stages_site_data_and_fixed_proxy_with_profile_before_player(self):
        self.runtime()
        original = {p.relative_to(self.target): p.read_bytes() for p in self.target.rglob("*") if p.is_file()}
        stage_swop(self.target, self.source)
        verify_swop(self.target)
        document = (self.target / "index.html").read_text()
        tag = SWOP["bootstrap_tag"]((self.target / "local/hosted.js").read_text())
        self.assertLess(document.index(tag), document.index('/player-loader.js'))
        graph = self.profile()["epg"]["workerUrl"].split("/")[2]
        self.assertRegex(graph, r"^[0-9a-f]{64}$")
        for relative, data in original.items():
            if relative != Path("index.html"):
                self.assertEqual((self.target / relative).read_bytes(), data)
        graph_files = {p.relative_to(self.target / "hosted-runtime" / graph).as_posix()
                       for p in (self.target / "hosted-runtime").rglob("*") if p.is_file()}
        self.assertEqual(graph_files, {p.as_posix() for p in SWOP["GRAPH_ASSETS"]})
        for relative in SWOP["GRAPH_ASSETS"]:
            self.assertEqual((self.target / "hosted-runtime" / graph / relative).read_bytes(), original[relative])
        profile = self.profile()["epg"]
        self.assertEqual((profile["mode"], profile["apiBase"], profile["sourceId"]),
                         ("server", "/epg/v1", "epg-one"))
        self.assertEqual(profile["serverWorkerUrl"], "/hosted-runtime/" + graph + "/hosted/epg-server.js")
        self.assertEqual(profile["diagnosticsUrl"], "/hosted-runtime/" + graph + "/hosted/epg-diagnostics.js")
        self.assertEqual(profile["source"], "https://cdn.epg.one/epg2.xml.gz")
        self.assertEqual(self.profile()["stalker"], SWOP["HOSTED_CONFIG"]["stalker"])
        self.assertEqual(set(json.loads((self.target / ".herenow/proxy.json").read_text())["proxies"]),
                         {"/vportal/provider-1", "/vportal/artwork/hls-proxy-2560801/logos/*",
                          "/epg/v1/match", "/epg/v1/programmes", "/ott-control/api/device-transport", "/ott-control/api/discovery",
                          "/stalker/provider-1", "/stalker/provider-2", "/stalker/provider-3"})
        self.assertEqual(self.profile()["artwork"], SWOP["HOSTED_CONFIG"]["artwork"])

    def test_hosted_artwork_route_is_scoped_and_backed_by_a_fixed_proxy_prefix(self):
        routes = SWOP["HOSTED_CONFIG"]["artwork"]["routes"]
        self.assertEqual(routes, [{
            "upstream": "http://hls-proxy.2560801.xyz:9999/logos/",
            "path": "/vportal/artwork/hls-proxy-2560801/logos/",
        }])
        self.assertRegex(routes[0]["path"], r"^/vportal/artwork/[a-z0-9-]+(?:/[a-z0-9-]+)+/$")
        proxy = SWOP["EXPECTED_PROXY"]["proxies"][routes[0]["path"] + "*"]
        self.assertEqual(proxy, {
            "upstream": "http://hls-proxy.2560801.xyz:9999/logos/",
            "method": "GET",
            "headers": {"Accept": "image/png,image/jpeg,image/gif,image/webp"},
            "rateLimit": "72000/hour/ip",
        })
        self.assertNotIn("Authorization", proxy["headers"])
        self.assertTrue(SWOP["ARTWORK_FILE_PATTERN"].fullmatch(SWOP["ARTWORK_PROBE_FILE"]))
        verify = SWOP["verify_artwork_routes"]
        verify(SWOP["HOSTED_CONFIG"], SWOP["EXPECTED_PROXY"])
        for mutate in (
            lambda c, p: c["artwork"]["routes"].clear(),
            lambda c, p: c["artwork"]["routes"][0].update(path="/vportal/artwork/hls-proxy-2560801/"),
            lambda c, p: c["artwork"]["routes"][0].update(path="/vportal/artwork/hls-proxy-2560801/logos/../x/"),
            lambda c, p: c["artwork"]["routes"][0].update(upstream="http://user:secret@hls-proxy.2560801.xyz:9999/logos/"),
            lambda c, p: c["artwork"]["routes"][0].update(upstream="http://hls-proxy.2560801.xyz:9999/logos/?x=1"),
            lambda c, p: c["artwork"]["routes"][0].update(upstream="http://hls-proxy.2560801.xyz:9999/logos"),
            lambda c, p: c["artwork"]["routes"].append(dict(c["artwork"]["routes"][0])),
            lambda c, p: p["proxies"][routes[0]["path"] + "*"].update(method="POST"),
            lambda c, p: p["proxies"][routes[0]["path"] + "*"].update(upstream="https://attacker.example/logos/"),
            lambda c, p: p["proxies"][routes[0]["path"] + "*"]["headers"].update(
                Authorization="Bearer accidentally-pasted-secret"),
            lambda c, p: p["proxies"].update({"/vportal/artwork/hls-proxy-2560801/other/*": dict(proxy)}),
            lambda c, p: p["proxies"].pop(routes[0]["path"] + "*"),
        ):
            config, proxies = copy.deepcopy(SWOP["HOSTED_CONFIG"]), copy.deepcopy(SWOP["EXPECTED_PROXY"])
            mutate(config, proxies)
            with self.subTest(config=config, proxies=proxies), \
                    self.assertRaisesRegex(SystemExit, "Hosted artwork"):
                verify(config, proxies)

    def test_hosted_control_helper_is_verified_and_runs_before_player(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "index.html"
        original = path.read_text()
        tag = SWOP["control_bootstrap_tag"](self.target)
        self.assertLess(original.index("local/hosted.js"), original.index("dist/control-transport.js"))
        self.assertLess(original.index("dist/control-transport.js"), original.index("/player-loader.js"))
        for changed in (original.replace(tag, ""), original.replace(tag, tag + tag),
                        original.replace(tag, tag.replace("<script ", "<script async ")),
                        original.replace(tag, "<template>" + tag + "</template>"),
                        original.replace(tag, "").replace("</head>", tag + "</head>")):
            path.write_text(changed)
            with self.subTest(changed=changed), self.assertRaises(SystemExit):
                verify_swop(self.target)
        path.write_text(original)
        helper = self.target / SWOP["CONTROL_RUNTIME_PATH"]
        helper.write_text("window.__OTT_CONTROL_TRANSPORT_VERSION__=2;")
        with self.assertRaisesRegex(SystemExit, "version 1"):
            verify_swop(self.target)

    def test_discovery_uses_content_addressed_public_file_and_only_changes_profile_hash(self):
        raw = (self.source / SWOP["CONTROL_DISCOVERY_PATH"]).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        endpoint = "https://player.ottplay.here.now/local/control-discovery." + digest + ".json"
        assignment = 'window.__OTT_CONTROL_DISCOVERY_URL__ = "' + endpoint + '";\n'
        self.assertEqual(SWOP["CONTROL_DISCOVERY_URL"], endpoint)
        self.assertEqual(SWOP["CONTROL_DISCOVERY_SCRIPT"], assignment)
        self.assertEqual(self.profile(self.source), SWOP["HOSTED_CONFIG"])
        self.runtime()
        old_graph, old_files = SWOP["runtime_graph"](self.target)
        stage_swop(self.target, self.source)
        self.assertEqual((self.target / SWOP["CONTROL_DISCOVERY_PATH"]).read_bytes(), raw)
        self.assertEqual(SWOP["runtime_graph"](self.target), (old_graph, old_files))
        script = (self.target / "local/hosted.js").read_text()
        self.assertEqual(script.count(assignment), 1)
        legacy_profile = script[:-len(assignment)]
        expected_config = copy.deepcopy(SWOP["HOSTED_CONFIG"])
        expected_config["epg"]["workerUrl"] = "/hosted-runtime/" + old_graph + "/hosted/epg-worker.js"
        expected_config["epg"]["serverWorkerUrl"] = "/hosted-runtime/" + old_graph + "/hosted/epg-server.js"
        expected_config["epg"]["diagnosticsUrl"] = "/hosted-runtime/" + old_graph + "/hosted/epg-diagnostics.js"
        self.assertEqual(legacy_profile, SWOP["hosted_profile"](expected_config))
        self.assertNotEqual(SWOP["bootstrap_tag"](script), SWOP["bootstrap_tag"](legacy_profile))
        document = (self.target / "index.html").read_text()
        self.assertIn(SWOP["bootstrap_tag"](script), document)
        self.assertNotIn(SWOP["bootstrap_tag"](legacy_profile), document)
        for relative, data in old_files.items():
            self.assertEqual((self.graph() / relative).read_bytes(), data)

    def test_discovery_nominates_the_api_while_preserving_both_hosted_transport_bases(self):
        catalog = json.loads((self.source / SWOP["CONTROL_DISCOVERY_PATH"]).read_bytes())
        self.assertEqual(catalog, {"version": 1, "servers": [{
            "id": "home._ottplay-ctrl._tcp.alvit.cf.", "domain": "alvit.cf",
            "address": "https://www.2560801.xyz/ott-control",
        }]})
        self.assertEqual(self.profile(self.source)["controlTransport"], {
            "version": 1, "endpoint": "/ott-control/api/device-transport",
            "bases": ["https://player.ottplay.here.now/ott-control",
                      "https://www.2560801.xyz/ott-control"],
        })
        route = SWOP["EXPECTED_PROXY"]["proxies"]["/ott-control/api/discovery"]
        self.assertEqual(route, {
            "upstream": "https://www.2560801.xyz/ott-control/api/discovery",
            "method": "GET", "headers": {"Accept": "application/json",
                "User-Agent": "OTT-play-control-discovery/1.0"},
            "rateLimit": "1200/hour/ip",
        })

    def test_discovery_assignment_tampering_is_rejected_in_template_and_stage(self):
        self.runtime()
        stage_swop(self.target, self.source)
        assignment = SWOP["CONTROL_DISCOVERY_SCRIPT"]
        for directory, template in ((self.source, True), (self.target, False)):
            path = directory / "local/hosted.js"
            original = path.read_text()
            for changed in (original.replace(assignment, ""),
                            original.replace("https://player.ottplay.here.now/", "http://player.ottplay.here.now/"),
                            original.replace("https://player.ottplay.here.now/", "https://attacker.example/"),
                            original.replace("https://player.ottplay.here.now/", "https://user:secret@player.ottplay.here.now/"),
                            original.replace(".json\";", ".json?token=unexpected\";"),
                            original + assignment,
                            original + "window.extra = true;\n"):
                path.write_text(changed)
                with self.subTest(template=template, changed=changed), self.assertRaisesRegex(SystemExit, "Hosted public configuration"):
                    verify_swop(directory, template=template)
            path.write_text(original)
            verify_swop(directory, template=template)

    def test_discovery_manifest_is_exact_pinned_and_stock_rejects_extra_versions(self):
        path = self.source / SWOP["CONTROL_DISCOVERY_PATH"]
        raw = path.read_bytes()
        path.write_bytes(raw + b" ")
        with self.assertRaisesRegex(SystemExit, "digest"):
            verify_swop(self.source, template=True)
        path.write_bytes(raw)
        extra = self.source / ("local/control-discovery." + "a" * 64 + ".json")
        extra.write_bytes(raw)
        with self.assertRaisesRegex(SystemExit, "unexpected manifests"):
            verify_swop(self.source, template=True)
        extra.unlink()
        verify_swop(self.source, template=True)

    def test_discovery_rejects_untrusted_schema_addresses_and_duplicates(self):
        valid = json.loads((self.source / SWOP["CONTROL_DISCOVERY_PATH"]).read_bytes())
        values = [valid | {"token": "must-not-publish"}, valid | {"pairing_url": "https://other.example/api/pairings"},
                  valid | {"version": True}, valid | {"version": 2}, valid | {"servers": {}},
                  valid | {"servers": valid["servers"] * 17}, valid | {"servers": valid["servers"] * 2}]
        for field, content in (("password", "must-not-publish"), ("domain", "localhost"),
                               ("id", "unrelated._ottplay-ctrl._tcp.other.example."),
                               ("id", "HOME._ottplay-ctrl._tcp.alvit.cf."),
                               ("id", "home_bad._ottplay-ctrl._tcp.alvit.cf."),
                               ("address", None)):
            values.append(valid | {"servers": [valid["servers"][0] | {field: content}]})
        long_domain = ".".join(["a" * 63] * 3 + ["example"])
        values.append(valid | {"servers": [valid["servers"][0] | {
            "domain": long_domain, "id": "b" * 63 + "._ottplay-ctrl._tcp." + long_domain + "."}]})
        for address in ("http://controller.example.com", "https://user:secret@controller.example.com",
                        "https://controller.example.com?token=secret", "https://controller.example.com#fragment",
                        "https://controller.example.com?", "https://controller.example.com#",
                        "https://controller.example.com/../control", "https://controller.example.com/%2e%2e/control",
                        "https://controller.example.com:99999", "https://controller.example.com:443x",
                        "https://controller.example.com\\@attacker.example", "https://controller.example.com\n",
                        "https://127.0.0.1/control", "https://127.1/control", "https://0x7f.1/control",
                        "https://0177.0.0.01/control", "https://169.254.169.254/", "https://controller.local/control",
                        "https://controller.home.arpa/control", "https://controller.example.com/control/"):
            values.append(valid | {"servers": [valid["servers"][0] | {"address": address}]})
        for value in values:
            raw = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
            with self.subTest(value=value), self.assertRaises(ValueError):
                SWOP["validate_control_discovery"](raw, hashlib.sha256(raw).hexdigest())

    def test_discovery_rejects_duplicate_keys_noncanonical_bytes_and_oversize(self):
        for raw in (b'{"version":1,"version":1,"servers":[]}', b'{"version":1,"servers":[]}',
                    b'\xff', b' ' * (SWOP["MAX_DISCOVERY_BYTES"] + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                SWOP["validate_control_discovery"](raw, hashlib.sha256(raw).hexdigest())

    def test_discovery_accepts_empty_catalog_and_sixteen_distinct_public_bases(self):
        for count in (0, 16):
            value = {"version": 1, "servers": [
                {"id": f"home{i}._ottplay-ctrl._tcp.home.example.", "domain": "home.example",
                 "address": f"https://controller{i}.example.com:8443/ott-control"} for i in range(count)]}
            raw = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
            self.assertEqual(SWOP["validate_control_discovery"](raw, hashlib.sha256(raw).hexdigest()), value)

    def test_staging_rejects_existing_discovery_namespace_before_writing(self):
        self.runtime()
        (self.target / "local").mkdir()
        conflict = self.target / "local/control-discovery.unreviewed.json"
        conflict.write_text("do not overwrite")
        before = {p.relative_to(self.target): p.read_bytes() for p in self.target.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(SystemExit, "repository-owned control discovery"):
            stage_swop(self.target, self.source)
        self.assertEqual({p.relative_to(self.target): p.read_bytes() for p in self.target.rglob("*") if p.is_file()}, before)

    def test_rejects_leaked_credentials_and_changed_upstreams(self):
        path = self.source / ".herenow/proxy.json"
        original = json.loads(path.read_text())
        invalid = []
        for field, value in (("headers", {"Authorization": "Bearer accidentally-pasted-secret"}),
                             ("upstream", "https://attacker.example/session"),
                             ("method", "GET"), ("rateLimit", "999999/hour/ip")):
            mutated = copy.deepcopy(original)
            mutated["proxies"]["/vportal/provider-1"][field] = value
            invalid.append(mutated)
        invalid.append(original["proxies"])
        for value in invalid:
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                verify_swop(self.source, template=True)

    def test_stalker_routes_remain_exact_and_cannot_receive_inline_credentials(self):
        path = self.source / ".herenow/proxy.json"
        original = json.loads(path.read_text())
        for route in ("/stalker/provider-1", "/stalker/provider-2", "/stalker/provider-3"):
            for field, value in (("upstream", "https://unreviewed.example/"),
                                 ("method", "GET"), ("rateLimit", "999999/hour/ip"),
                                 ("headers", {"Authorization": "Bearer forbidden-inline-value"})):
                changed = copy.deepcopy(original)
                changed["proxies"][route][field] = value
                path.write_text(json.dumps(changed))
                with self.subTest(route=route, field=field), self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                    verify_swop(self.source, template=True)
            changed = copy.deepcopy(original)
            del changed["proxies"][route]
            path.write_text(json.dumps(changed))
            with self.subTest(route=route, removed=True), self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                verify_swop(self.source, template=True)

    def test_legacy_and_wildcard_infrastructure_routes_cannot_reappear(self):
        path = self.source / ".herenow/proxy.json"
        original = json.loads(path.read_text())
        for route in ("/m3u/match-channels", "/m3u/match-logos", "/epg/*", "/logo/*",
                      "/epg/v1/*", "/epg/v1/health", "/swop/session", "/swop/val",
                      "/vportal/api", "/m3u/cp.php", "/*"):
            changed = copy.deepcopy(original)
            changed["proxies"][route] = {"upstream": "https://epg.2560801.xyz/", "method": "POST"}
            path.write_text(json.dumps(changed))
            with self.subTest(route=route), self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                verify_swop(self.source, template=True)

    def test_epg_routes_require_exact_upstreams_methods_and_limits(self):
        path = self.source / ".herenow/proxy.json"
        original = json.loads(path.read_text())
        origin = SWOP["EPG_API_URL"].removesuffix("/epg/v1")
        for route, method in (("/epg/v1/match", "GET"), ("/epg/v1/programmes", "POST")):
            for field, value in (("method", method), ("upstream", "https://attacker.example/"),
                                 ("upstream", origin.replace("https:", "http:") + route),
                                 ("upstream", origin + route + "?source=unreviewed"),
                                 ("upstream", "https://epg.2560801.xyz" + route),
                                 ("headers", {"Authorization": "Bearer must-not-publish"}),
                                 ("rateLimit", "999999/hour/ip")):
                changed = copy.deepcopy(original)
                changed["proxies"][route][field] = value
                path.write_text(json.dumps(changed))
                with self.subTest(route=route, field=field, value=value), self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                    verify_swop(self.source, template=True)

    def test_server_profile_cannot_silently_select_a_client_feed_or_foreign_api(self):
        path = self.source / "local/hosted.js"
        original = path.read_text()
        for key, value in (("mode", "client"), ("apiBase", "https://attacker.example/epg/v1"),
                           ("sourceId", "arbitrary-feed"), ("serverWorkerUrl", "/hosted/epg-worker.js"),
                           ("diagnosticsUrl", "https://attacker.example/diagnostics.js"),
                           ("diagnosticsUrl", "/hosted/epg-worker.js")):
            changed = copy.deepcopy(SWOP["HOSTED_CONFIG"])
            changed["epg"][key] = value
            path.write_text("window.__OTTPLAY_HOSTED__ = " + json.dumps(changed, indent=2) + ";\n" + SWOP["CONTROL_DISCOVERY_SCRIPT"])
            with self.subTest(key=key), self.assertRaisesRegex(SystemExit, "Hosted public configuration"):
                verify_swop(self.source, template=True)
        path.write_text(original)
        verify_swop(self.source, template=True)

    def test_vportal_exact_route_cannot_become_open_proxy(self):
        path = self.source / ".herenow/proxy.json"
        original = json.loads(path.read_text())
        for routes in ({}, {"/vportal/*": original["proxies"]["/vportal/provider-1"]}):
            path.write_text(json.dumps({"proxies": routes}))
            with self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
                verify_swop(self.source, template=True)

    def test_legacy_swop_settings_cannot_reactivate_retired_worker(self):
        path = self.source / "local/swop.json"
        for value in ({"swopBaseUrl": "/swop"}, {"clientId": "shared-device"},
                      {"token": "accidentally-pasted-secret"}):
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(SystemExit, "SWOP public configuration"):
                verify_swop(self.source, template=True)

    def test_data_schema_requires_reviewed_bounds_and_allows_pairing(self):
        path = self.source / ".herenow/data.json"
        original = json.loads(path.read_text())
        changed = copy.deepcopy(original)
        changed["collections"]["swop_pairs"]["fields"]["reply"]["maxLength"] = 999999
        missing_mutation = copy.deepcopy(original)
        del missing_mutation["collections"]["swop_pairs"]["publicMutation"]
        for value in ({"collections": {}}, changed, missing_mutation):
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(SystemExit, "SWOP Site Data manifest"):
                verify_swop(self.source, template=True)

    def test_profile_changes_require_review(self):
        path = self.source / "local/hosted.js"
        path.write_text(path.read_text().replace('"version": 1', '"version": 2'))
        with self.assertRaisesRegex(SystemExit, "Hosted public configuration"):
            verify_swop(self.source, template=True)

    def test_rejects_duplicate_json_keys(self):
        (self.source / "local/swop.json").write_text('{"token":"x","token":"y"}')
        with self.assertRaisesRegex(SystemExit, "duplicate keys"):
            verify_swop(self.source, template=True)

    def test_rejects_additional_publication_control_files(self):
        (self.source / ".herenow/credentials").write_text("must-not-publish")
        with self.assertRaisesRegex(SystemExit, "unexpected publication controls"):
            verify_swop(self.source, template=True)

    def test_rejects_file_and_parent_symlinks(self):
        for relative in ("local/swop.json", "local/hosted.js", ".herenow/proxy.json", ".herenow/data.json",
                         SWOP["CONTROL_DISCOVERY_PATH"].as_posix(), "local", ".herenow"):
            path = self.source / relative
            original = path.with_name(path.name + ".original")
            path.rename(original)
            path.symlink_to(original)
            with self.subTest(path=relative), self.assertRaises(SystemExit):
                verify_swop(self.source, template=True)
            path.unlink()
            original.rename(path)

    def test_staging_rejects_hidden_controls_and_dangling_symlinks(self):
        path = self.target / ".herenow"
        path.mkdir()
        with self.assertRaisesRegex(SystemExit, "conflicts"):
            stage_swop(self.target, self.source)
        path.rmdir()
        path.symlink_to(self.root / "missing")
        with self.assertRaisesRegex(SystemExit, "conflicts"):
            stage_swop(self.target, self.source)
        self.assertFalse((self.target / "local").exists())

    def test_invalid_source_does_not_stage_files(self):
        (self.source / ".herenow/proxy.json").write_text("{}")
        with self.assertRaisesRegex(SystemExit, "SWOP proxy manifest"):
            stage_swop(self.target, self.source)
        self.assertEqual([p.name for p in self.target.iterdir()], ["index.html"])

    def test_old_runtime_or_root_decoy_cannot_pass_guard(self):
        (self.target / "player.js").write_text('"hosted-profile-v1"; "ottplay.swop.v2";')
        with self.assertRaisesRegex(SystemExit, "compatible dist/player.js"):
            verify_swop_runtime(self.target)
        for script in ('var sessionToken="";', '"hosted-profile-v1";', '"ottplay.swop.v2";'):
            self.runtime(script)
            with self.assertRaisesRegex(SystemExit, "SWOP relay requires"):
                verify_swop_runtime(self.target)
        self.runtime()
        verify_swop_runtime(self.target)

    def test_control_discovery_requires_exact_version_one_capability(self):
        existing = 'window.__OTTPLAY_HOSTED_PROTOCOL__="hosted-profile-v1"; var protocol="ottplay.swop.v2"; window.__OTT_HOSTED_EPG_SERVER_VERSION__=1; window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;'
        for marker in ("", "window.__OTT_CONTROL_DISCOVERY_VERSION__=2;",
                       "window.__OTT_CONTROL_DISCOVERY_VERSION__=10;",
                       "window.__OTT_CONTROL_DISCOVERY_VERSION__=1+1;",
                       'window.__OTT_CONTROL_DISCOVERY_VERSION__="1";',
                       "other.window.__OTT_CONTROL_DISCOVERY_VERSION__=1;"):
            self.runtime(existing + marker)
            with self.subTest(marker=marker), self.assertRaisesRegex(SystemExit, "Hosted control discovery requires"):
                verify_swop_runtime(self.target)
        for marker in ("window.__OTT_CONTROL_DISCOVERY_VERSION__=1;",
                       "window.__OTT_CONTROL_DISCOVERY_VERSION__ = 1;",
                       "window.__OTT_CONTROL_DISCOVERY_VERSION__=1,window.next=true;"):
            self.runtime(existing + marker)
            verify_swop_runtime(self.target)

    def test_server_epg_requires_exact_version_one_capability(self):
        existing = ('window.__OTTPLAY_HOSTED_PROTOCOL__="hosted-profile-v1"; var protocol="ottplay.swop.v2"; '
                    'window.__OTT_CONTROL_DISCOVERY_VERSION__=1; window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;')
        for marker in ("", "window.__OTT_HOSTED_EPG_SERVER_VERSION__=2;",
                       "window.__OTT_HOSTED_EPG_SERVER_VERSION__=10;",
                       "window.__OTT_HOSTED_EPG_SERVER_VERSION__=1+1;",
                       'window.__OTT_HOSTED_EPG_SERVER_VERSION__="1";',
                       "other.window.__OTT_HOSTED_EPG_SERVER_VERSION__=1; window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;"):
            self.runtime(existing + marker)
            with self.subTest(marker=marker), self.assertRaisesRegex(SystemExit, "Hosted server EPG requires"):
                verify_swop_runtime(self.target)
        for marker in ("window.__OTT_HOSTED_EPG_SERVER_VERSION__=1; window.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__=1;",
                       "window.__OTT_HOSTED_EPG_SERVER_VERSION__ = 1;",
                       "window.__OTT_HOSTED_EPG_SERVER_VERSION__=1,window.next=true;"):
            self.runtime(existing + marker)
            verify_swop_runtime(self.target)

    def test_missing_worker_dependency_or_companion_stops_publication(self):
        self.runtime()
        for relative in SWOP["REQUIRED_RUNTIME_ASSETS"]:
            path = self.target / relative
            path.unlink()
            with self.subTest(path=relative), self.assertRaisesRegex(SystemExit, "Hosted runtime asset"):
                verify_swop_runtime(self.target)
            path.write_bytes(SWOP["WORKER_HEADER"] + b"self.onmessage = function () {};\n" if relative == Path("hosted/epg-worker.js") else b"/* runtime-fixture */\n")

    def test_delayed_duplicate_or_async_bootstrap_is_rejected(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "index.html"
        original = path.read_text()
        tag = SWOP["bootstrap_tag"]((self.target / "local/hosted.js").read_text())
        for changed in (original.replace(tag, ''),
                        original.replace(tag, tag * 2),
                        original.replace(tag, tag.replace('<script ', '<script async ')),
                        original.replace(tag, '<script src="/first.js"></script>' + tag),
                        original.replace(tag, '<!-- ' + tag + ' -->'),
                        original.replace(tag, '<template>' + tag + '</template>'),
                        original.replace(tag, '<noscript>' + tag + '</noscript>'),
                        original.replace(tag, SWOP["BOOTSTRAP_TAG"]),
                        original.replace(tag, tag.replace('?v=', '?old='))):
            path.write_text(changed)
            with self.assertRaisesRegex(SystemExit, "Hosted bootstrap"):
                verify_swop(self.target)

    def test_runtime_assets_reject_symlinks(self):
        self.runtime()
        for relative in ("dist/player.js", "dist", "hosted/epg-worker.js", "hosted/pako-inflate.js",
                         "hosted/sax.js", "js/runtime-polyfills.js", "js/ottplay-core.js", "js", "swop-input"):
            path = self.target / relative
            original = path.with_name(path.name + ".original")
            path.rename(original)
            path.symlink_to(original)
            with self.subTest(path=relative), self.assertRaises(SystemExit):
                verify_swop_runtime(self.target)
            path.unlink()
            original.rename(path)

    def test_self_closing_nonvoid_elements_cannot_hide_the_bootstrap(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "index.html"
        original = path.read_text()
        tag = SWOP["bootstrap_tag"]((self.target / "local/hosted.js").read_text())
        for wrapper in ("template", "noscript", "script", "style", "title", "textarea"):
            changed = original.replace(tag, "<" + wrapper + "/>" + tag + "</" + wrapper + ">")
            path.write_text(changed)
            with self.subTest(wrapper=wrapper), self.assertRaisesRegex(SystemExit, "Hosted bootstrap"):
                verify_swop(self.target)
        # Unlike non-void containers, a self-closing meta stays outside the
        # script's ancestry and must not reject an active synchronous profile.
        path.write_text(original.replace(tag, '<meta charset="utf-8"/>' + tag))
        verify_swop(self.target)

    def test_raw_text_cannot_forge_a_head_for_an_inert_bootstrap(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "index.html"
        original = path.read_text()
        tag = SWOP["bootstrap_tag"]((self.target / "local/hosted.js").read_text())
        for wrapper in ("template", *SWOP["_BootstrapParser"].CDATA_CONTENT_ELEMENTS):
            for ending in (">", "/>"):
                # These apparent head tags are text in the browser, not active
                # containers in which the following profile can execute.
                changed = original.replace(tag, "<" + wrapper + ending + "</head><head>" + tag + "</" + wrapper + ">")
                path.write_text(changed)
                with self.subTest(wrapper=wrapper, ending=ending), self.assertRaisesRegex(SystemExit, "Hosted bootstrap"):
                    verify_swop(self.target)

    def test_plaintext_cannot_hide_or_fake_an_active_bootstrap(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "index.html"
        original = path.read_text()
        tag = SWOP["bootstrap_tag"]((self.target / "local/hosted.js").read_text())
        for ending in (">", "/>"):
            for content in (tag + "</plaintext>",
                            "</head><head>" + tag + "</plaintext>",
                            "</plaintext>" + tag):
                # Neither a slash nor an apparent end tag ends HTML plaintext.
                path.write_text(original.replace(tag, "<plaintext" + ending + content))
                with self.subTest(ending=ending, content=content), self.assertRaisesRegex(SystemExit, "Hosted bootstrap"):
                    verify_swop(self.target)
        path.write_text(original)
        verify_swop(self.target)

    def test_dependency_only_change_invalidates_graph_profile_and_bootstrap(self):
        self.runtime()
        release = self.root / "release"
        shutil.copytree(self.target, release)
        stage_swop(self.target, self.source)
        old_profile = (self.target / "local/hosted.js").read_bytes()
        old_worker = (self.target / "hosted/epg-worker.js").read_bytes()
        same = self.root / "identical"
        shutil.copytree(release, same)
        stage_swop(same, self.source)
        self.assertEqual((same / "local/hosted.js").read_bytes(), old_profile)
        for index, dependency in enumerate(SWOP["GRAPH_ASSETS"][1:]):
            with self.subTest(dependency=dependency):
                target = self.root / ("changed-" + str(index))
                shutil.copytree(release, target)
                asset = target / dependency
                asset.write_bytes(asset.read_bytes() + b"/* new release */\n")
                stage_swop(target, self.source)
                verify_swop(target)
                new_profile = (target / "local/hosted.js").read_bytes()
                self.assertNotEqual(new_profile, old_profile)
                self.assertNotEqual(self.profile(target)["epg"]["workerUrl"], self.profile()["epg"]["workerUrl"])
                self.assertEqual((target / "hosted/epg-worker.js").read_bytes(), old_worker)
                self.assertIn("?v=" + hashlib.sha256(new_profile).hexdigest(), (target / "index.html").read_text())
                self.assertNotIn(hashlib.sha256(old_profile).hexdigest(), (target / "index.html").read_text())
                index = target / "index.html"
                index.write_text(index.read_text().replace(hashlib.sha256(new_profile).hexdigest(), hashlib.sha256(old_profile).hexdigest()))
                with self.assertRaisesRegex(SystemExit, "Hosted bootstrap"):
                    verify_swop(target)

    def test_worker_relative_imports_resolve_within_the_seven_file_graph(self):
        self.runtime()
        stage_swop(self.target, self.source)
        worker_url = self.profile()["epg"]["workerUrl"]
        worker = (self.target / worker_url.lstrip("/")).read_bytes()
        imports = re.findall(rb'"([^"]+)"', worker.splitlines()[0])
        self.assertEqual(len(imports), 4)
        prefix = "/" + self.graph().relative_to(self.target).as_posix() + "/"
        for name in imports:
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(worker_url), name.decode()))
            self.assertTrue(resolved.startswith(prefix))
            relative = Path(resolved.removeprefix(prefix))
            self.assertIn(relative, SWOP["GRAPH_ASSETS"])
            self.assertEqual((self.target / resolved.lstrip("/")).read_bytes(), (self.target / relative).read_bytes())

    def test_server_worker_cannot_load_mutable_imported_dependencies(self):
        self.runtime()
        (self.target / "hosted/epg-server.js").write_text('importScripts("/mutable-server-helper.js");')
        with self.assertRaisesRegex(SystemExit, "server worker must be self-contained"):
            stage_swop(self.target, self.source)
        self.assertFalse((self.target / "hosted-runtime").exists())

    def test_diagnostics_ui_cannot_load_imported_dependencies(self):
        self.runtime()
        asset = self.target / "hosted/epg-diagnostics.js"
        for value in ('importScripts("/mutable.js");', 'require("./helper");',
                      'import("./helper.js");', 'import helper from "./helper.js";',
                      'export { helper };'):
            asset.write_text(value)
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "diagnostics UI must be self-contained"):
                stage_swop(self.target, self.source)
            self.assertFalse((self.target / "hosted-runtime").exists())

    def test_unreviewed_worker_import_graph_is_rejected_before_staging(self):
        self.runtime()
        worker = self.target / "hosted/epg-worker.js"
        original = worker.read_bytes()
        for value in (original.replace(b'"sax.js"', b'"sax.js?v=old"'),
                      original.replace(b'"pako-inflate.js", "sax.js"', b'"sax.js", "pako-inflate.js"'),
                      original.replace(b'"sax.js"', b'"sax" + ".js"'),
                      b"/* changed loader */\n" + original,
                      original + b'importScripts("other.js");\n',
                      original + b'self["importScripts"]("other.js");\n'):
            worker.write_bytes(value)
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "import graph"):
                stage_swop(self.target, self.source)
            self.assertFalse((self.target / "hosted-runtime").exists())
            self.assertFalse((self.target / "local").exists())

    def test_staged_graph_missing_changed_extra_and_conflicting_paths_are_rejected(self):
        self.runtime()
        stage_swop(self.target, self.source)
        for case in ("missing", "changed", "source-changed", "extra-file", "extra-directory", "other-generation"):
            target = self.root / case
            shutil.copytree(self.target, target)
            graph = self.graph(target)
            if case == "missing":
                (graph / "hosted/sax.js").unlink()
            elif case == "changed":
                (graph / "hosted/sax.js").write_text("tampered")
            elif case == "source-changed":
                (target / "js/ottplay-core.js").write_text("different release")
            elif case == "extra-file":
                (graph / "hosted/extra.js").write_text("extra")
            elif case == "extra-directory":
                (graph / "empty").mkdir()
            else:
                (target / "hosted-runtime" / ("0" * 64)).mkdir()
            with self.subTest(case=case), self.assertRaisesRegex(SystemExit, "Hosted runtime graph"):
                verify_swop(target)

    def test_staged_graph_rejects_symlinks_at_every_level(self):
        self.runtime()
        stage_swop(self.target, self.source)
        graph = self.graph().relative_to(self.target)
        for index, relative in enumerate((Path("hosted-runtime"), graph, graph / "hosted", graph / "js",
                                          *(graph / file for file in SWOP["GRAPH_ASSETS"]))):
            target = self.root / ("symlink-" + str(index))
            shutil.copytree(self.target, target)
            path = target / relative
            outside = self.root / ("outside-" + str(index))
            path.rename(outside)
            path.symlink_to(outside)
            with self.subTest(path=relative), self.assertRaises(SystemExit):
                verify_swop(target)

    def test_generated_profile_only_changes_reviewed_worker_location(self):
        self.runtime()
        stage_swop(self.target, self.source)
        path = self.target / "local/hosted.js"
        original = path.read_text()
        for value in (SWOP["HOSTED_SCRIPT"],
                      original.replace(self.profile()["epg"]["workerUrl"], "/hosted-runtime/" + "0" * 64 + "/hosted/epg-worker.js"),
                      original.replace('"version": 1', '"version": 2'),
                      original.replace('"collection": "swop_pairs"', '"collection": "other"'),
                      original.replace(SWOP["PROVIDER_URL"], "https://attacker.example/")):
            path.write_text(value)
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "Hosted public configuration"):
                verify_swop(self.target)

    def test_stage_rejects_any_existing_runtime_namespace(self):
        self.runtime()
        path = self.target / "hosted-runtime"
        for kind in ("directory", "file", "dangling-symlink"):
            if kind == "directory":
                path.mkdir()
            elif kind == "file":
                path.write_text("archive conflict")
            else:
                path.symlink_to(self.root / "does-not-exist")
            with self.subTest(kind=kind), self.assertRaisesRegex(SystemExit, "conflicts"):
                stage_swop(self.target, self.source)
            self.assertFalse((self.target / "local").exists())
            if kind == "directory":
                path.rmdir()
            else:
                path.unlink()

    def test_staged_verification_cannot_fall_back_to_template(self):
        self.runtime()
        stage_swop(self.target, self.source)
        with self.assertRaisesRegex(SystemExit, "Hosted template"):
            verify_swop(self.target, template=True)
        shutil.rmtree(self.target / "hosted-runtime")
        (self.target / "index.html").unlink()
        (self.target / "local/hosted.js").write_text(SWOP["HOSTED_SCRIPT"])
        with self.assertRaisesRegex(SystemExit, "Hosted runtime graph"):
            verify_swop(self.target)

    def test_original_runtime_symlinks_cannot_enter_staged_graph(self):
        self.runtime()
        for relative in SWOP["GRAPH_ASSETS"]:
            path = self.target / relative
            backup = self.root / (relative.name + ".original")
            path.rename(backup)
            path.symlink_to(backup)
            with self.subTest(path=relative), self.assertRaises(SystemExit):
                stage_swop(self.target, self.source)
            self.assertFalse((self.target / "hosted-runtime").exists())
            path.unlink()
            backup.rename(path)


if __name__ == "__main__":
    unittest.main()
