#!/usr/bin/env python3
"""Verify the live here.now site carries the reviewed hosted profile and artwork route."""
import argparse
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from swop import (
    ARTWORK_ACCEPT,
    ARTWORK_PROBE_FILE,
    ARTWORK_ROUTE_PATH,
    CONTROL_DISCOVERY_PATH,
    CONTROL_DISCOVERY_SHA256,
    CONTROL_DISCOVERY_SCRIPT,
    CONTROL_RUNTIME_PATH,
    HOSTED_CONFIG,
    _BootstrapParser,
    bootstrap_tag,
    control_bootstrap_tag,
    validate_control_discovery,
    verify_swop,
)


PUBLIC_ORIGIN = "https://player.ottplay.here.now"
ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "OTT-play-hosted-profile/1.0"
HTTP_TIMEOUT_SECONDS = 15
MAX_INDEX_BYTES = 2_000_000
MAX_PROFILE_BYTES = 65_536
MAX_DISCOVERY_BYTES = 8192
MAX_JSON_BYTES = 65_536
MAX_ARTWORK_BYTES = 4 * 1024 * 1024
GRAPH_URL_PATTERN = re.compile(
    r"^/hosted-runtime/([0-9a-f]{64})/hosted/(epg-worker|epg-server|epg-diagnostics)\.js$"
)
HOSTED_PREFIX = "window.__OTTPLAY_HOSTED__ = "
HOSTED_SUFFIX = ";\n" + CONTROL_DISCOVERY_SCRIPT
CONTROL_VERSION_MARKER = re.compile(
    rb"__OTT_CONTROL_TRANSPORT_VERSION__\s*=\s*1\b"
)
CONTROL_BOOTSTRAP = re.compile(
    r'<script src="/dist/control-transport\.js\?v=([0-9a-f]{64})">'
)
HOSTED_BOOTSTRAP = re.compile(
    r'<script src="/local/hosted\.js\?v=([0-9a-f]{64})">'
)
HTML_MEDIA = {"text/html"}
JS_MEDIA = {"text/javascript", "application/javascript"}
JSON_MEDIA = {"application/json"}
PNG_MEDIA = {"image/png"}


class ProbeError(ValueError):
    """Only closed diagnostic labels and an optional numeric status escape IO."""

    def __init__(self, reason, http_status=None):
        self.diagnostic = {"status": "failed", "reason": reason}
        if type(http_status) is int and 100 <= http_status <= 599:
            self.diagnostic["http_status"] = http_status
        super().__init__(reason)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_handler():
    context = ssl.create_default_context()
    context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
    level = os.environ.get("OTTPLAY_TLS_SECURITY_LEVEL")
    if level is not None:
        if level not in ("2", "3", "4", "5"):
            raise ProbeError("invalid_tls_configuration")
        if int(level) > context.security_level:
            ciphers = ":".join(cipher["name"] for cipher in context.get_ciphers()
                               if cipher["protocol"] != "TLSv1.3")
            context.set_ciphers(ciphers + ":@SECLEVEL=" + level)
    return HTTPSHandler(context=context)


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def reject_constant(_value):
    raise ValueError("invalid constant")


def media_type(headers, allowed):
    values = (headers.get_all("Content-Type", [])
              if hasattr(headers, "get_all") else [headers.get("Content-Type")])
    if len(values) != 1 or not isinstance(values[0], str) or len(values[0]) > 256:
        raise ProbeError("unexpected_content_type")
    value = values[0].partition(";")[0].strip().lower()
    if value not in allowed:
        raise ProbeError("unexpected_content_type")
    return value


def request(open_url, path, *, method="GET", body=None, headers=None,
            limit=MAX_INDEX_BYTES, media=HTML_MEDIA):
    url = PUBLIC_ORIGIN + path
    request_headers = {"Accept": "*/*", "User-Agent": USER_AGENT}
    request_headers.update(headers or {})
    request_object = Request(url, data=body, headers=request_headers, method=method)
    try:
        with open_url(request_object, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status = response.status
            if 300 <= status < 400:
                raise ProbeError("redirect_rejected", status)
            if status != 200:
                raise ProbeError("http_status", status)
            if response.geturl() != url:
                raise ProbeError("redirect_rejected")
            media_type(response.headers, media)
            raw = response.read(limit + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        raise ProbeError("redirect_rejected" if 300 <= code < 400 else "http_status", code) from None
    except (URLError, OSError, HTTPException):
        raise ProbeError("transport_failed") from None
    if len(raw) > limit:
        raise ProbeError("response_size")
    return raw


def parse_json(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                           parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise ProbeError("invalid_json") from None
    if not isinstance(value, dict):
        raise ProbeError("invalid_json")
    return value


def parse_hosted_profile(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise ProbeError("invalid_hosted_profile") from None
    if not text.startswith(HOSTED_PREFIX) or not text.endswith(HOSTED_SUFFIX):
        raise ProbeError("invalid_hosted_profile")
    try:
        config = json.loads(text[len(HOSTED_PREFIX):-len(HOSTED_SUFFIX)],
                            object_pairs_hook=unique_object,
                            parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise ProbeError("invalid_hosted_profile") from None
    if not isinstance(config, dict):
        raise ProbeError("invalid_hosted_profile")
    return config


def validate_hosted_profile(config, expected=None):
    if expected is not None:
        if config != expected:
            raise ProbeError("hosted_profile_mismatch")
        return
    if config.get("version") != 1 or set(config) != set(HOSTED_CONFIG):
        raise ProbeError("hosted_profile_mismatch")
    epg = config.get("epg")
    reviewed = HOSTED_CONFIG["epg"]
    if (not isinstance(epg, dict) or set(epg) != set(reviewed)
            or any(epg.get(key) != reviewed[key] for key in
                   ("mode", "apiBase", "sourceId", "source", "refreshMs"))):
        raise ProbeError("hosted_profile_mismatch")
    graph = None
    for key, name in (("workerUrl", "epg-worker"),
                      ("serverWorkerUrl", "epg-server"),
                      ("diagnosticsUrl", "epg-diagnostics")):
        value = epg.get(key)
        match = GRAPH_URL_PATTERN.fullmatch(value) if isinstance(value, str) else None
        if not match or match[2] != name:
            raise ProbeError("hosted_profile_mismatch")
        if graph is None:
            graph = match[1]
        elif match[1] != graph:
            raise ProbeError("hosted_profile_mismatch")
    for section in ("controlTransport", "swop", "vportal", "artwork", "stalker"):
        if config.get(section) != HOSTED_CONFIG[section]:
            raise ProbeError("hosted_profile_mismatch")


def parse_bootstrap(document, expected_hosted=None, expected_control=None):
    parser = _BootstrapParser()
    try:
        parser.feed(document)
    except SystemExit:
        raise ProbeError("invalid_bootstrap_document") from None
    if document.count("local/hosted.js") != 1 or len(parser.scripts) < 2:
        raise ProbeError("missing_hosted_bootstrap")
    first = parser.scripts[0]
    hosted = HOSTED_BOOTSTRAP.fullmatch(first[0])
    if (not hosted or first[1] not in {("html", "head"), ("head",)}):
        raise ProbeError("missing_hosted_bootstrap")
    if expected_hosted is not None and first[0] != expected_hosted[:-9]:
        raise ProbeError("hosted_bootstrap_mismatch")
    second = parser.scripts[1]
    control = CONTROL_BOOTSTRAP.fullmatch(second[0])
    if (not control or second[1] not in {("html", "head"), ("head",)}):
        raise ProbeError("missing_control_bootstrap")
    if expected_control is not None and second[0] != expected_control[:-9]:
        raise ProbeError("control_bootstrap_mismatch")
    return hosted[1], control[1]


def check_epg(open_url):
    headers = {"Accept": "application/json", "Origin": PUBLIC_ORIGIN,
               "User-Agent": "OTT-play-EPG-check/2.0", "Cache-Control": "no-cache"}
    body = json.dumps({"version": 1, "source": "epg-one", "channels": [
        {"id": "ren-hd", "tvgId": "hlsproxy-382", "tvgName": "", "name": "РЕН ТВ HD"}
    ]}, ensure_ascii=False).encode()
    matched = parse_json(request(
        open_url, "/epg/v1/match", method="POST", body=body,
        headers={**headers, "Content-Type": "application/json"},
        limit=MAX_JSON_BYTES, media=JSON_MEDIA))
    if (type(matched.get("version")) is not int or matched["version"] != 1
            or matched.get("source") != "epg-one"
            or not isinstance(matched.get("generation"), str) or not matched["generation"]
            or type(matched.get("fetchedAt")) is not int or matched["fetchedAt"] <= 0
            or type(matched.get("stale")) is not bool
            or not isinstance(matched.get("mappings"), dict)):
        raise ProbeError("invalid_epg_response")
    channel = matched["mappings"].get("ren-hd")
    if (not isinstance(channel, dict) or not isinstance(channel.get("channelId"), str)
            or not channel["channelId"] or type(channel.get("shift")) is not int):
        raise ProbeError("epg_mapping_missing")
    query = urlencode({"channelId": channel["channelId"], "shift": channel["shift"],
                       "hours": 0, "generation": matched["generation"]})
    guide = parse_json(request(
        open_url, "/epg/v1/programmes?" + query, headers=headers,
        limit=MAX_JSON_BYTES, media=JSON_MEDIA))
    if (type(guide.get("version")) is not int or guide["version"] != 1
            or guide.get("source") != "epg-one"
            or guide.get("generation") != matched["generation"]
            or not isinstance(guide.get("rows"), list)):
        raise ProbeError("invalid_epg_response")
    return {"generation": matched["generation"], "programmes": len(guide["rows"])}


def check_artwork(open_url):
    path = ARTWORK_ROUTE_PATH + ARTWORK_PROBE_FILE
    raw = request(open_url, path, headers={"Accept": ARTWORK_ACCEPT},
                  limit=MAX_ARTWORK_BYTES, media=PNG_MEDIA)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) <= 8:
        raise ProbeError("invalid_artwork_response")
    return {"path": path, "bytes": len(raw)}


def check(stage=None, open_url=None):
    if open_url is None:
        open_url = build_opener(NoRedirect(), https_handler()).open
    expected_hosted = expected_control = expected_discovery = expected_config = None
    expected_tags = (None, None)
    mode = "live"
    if stage is not None:
        stage = Path(stage)
        try:
            verify_swop(stage)
        except (OSError, ValueError, SystemExit):
            raise ProbeError("invalid_stage_profile") from None
        mode = "staged"
        expected_hosted = (stage / "local/hosted.js").read_bytes()
        expected_control = control_bootstrap_tag(stage)
        expected_discovery = (stage / CONTROL_DISCOVERY_PATH).read_bytes()
        expected_config = parse_hosted_profile(expected_hosted)
        expected_tags = (bootstrap_tag(expected_hosted.decode("utf-8")), expected_control)
    else:
        try:
            verify_swop(ROOT / "static", template=True)
        except (OSError, ValueError, SystemExit):
            raise ProbeError("invalid_reviewed_profile") from None
        expected_discovery = (ROOT / "static" / CONTROL_DISCOVERY_PATH).read_bytes()

    index = request(open_url, "/", limit=MAX_INDEX_BYTES, media=HTML_MEDIA)
    try:
        document = index.decode("utf-8")
    except UnicodeError:
        raise ProbeError("invalid_bootstrap_document") from None
    hosted_hash, control_hash = parse_bootstrap(document, *expected_tags)

    hosted_raw = request(
        open_url, "/local/hosted.js?v=" + hosted_hash, limit=MAX_PROFILE_BYTES,
        media=JS_MEDIA)
    if hashlib.sha256(hosted_raw).hexdigest() != hosted_hash:
        raise ProbeError("hosted_profile_hash_mismatch")
    if expected_hosted is not None and hosted_raw != expected_hosted:
        raise ProbeError("hosted_profile_mismatch")
    config = parse_hosted_profile(hosted_raw)
    validate_hosted_profile(config, expected_config)

    control_raw = request(
        open_url, "/dist/control-transport.js?v=" + control_hash, limit=MAX_PROFILE_BYTES,
        media=JS_MEDIA)
    if hashlib.sha256(control_raw).hexdigest() != control_hash:
        raise ProbeError("control_runtime_hash_mismatch")
    if not CONTROL_VERSION_MARKER.search(control_raw):
        raise ProbeError("invalid_control_runtime")
    if stage is not None and control_raw != (stage / CONTROL_RUNTIME_PATH).read_bytes():
        raise ProbeError("control_runtime_mismatch")

    discovery_raw = request(
        open_url, "/" + CONTROL_DISCOVERY_PATH.as_posix(), limit=MAX_DISCOVERY_BYTES,
        media=JSON_MEDIA)
    if discovery_raw != expected_discovery:
        raise ProbeError("control_discovery_mismatch")
    try:
        validate_control_discovery(discovery_raw, CONTROL_DISCOVERY_SHA256)
    except ValueError:
        raise ProbeError("invalid_control_discovery") from None

    epg = check_epg(open_url)
    artwork = check_artwork(open_url)
    return {
        "status": "ok",
        "mode": mode,
        "origin": PUBLIC_ORIGIN,
        "hosted_profile_sha256": hosted_hash,
        "control_runtime_sha256": control_hash,
        "control_discovery_sha256": CONTROL_DISCOVERY_SHA256,
        "epg": epg,
        "artwork": artwork,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("stage", nargs="?", type=Path,
                        help="prepared stock site directory to compare byte for byte")
    args = parser.parse_args(argv)
    try:
        result = check(args.stage)
    except ProbeError as error:
        print(json.dumps(error.diagnostic, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
