"""Stage and verify the reviewed here.now deployment profile."""
import hashlib
from html.parser import HTMLParser
import ipaddress
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit


CONFIG_PATH = Path("local/swop.json")
HOSTED_PATH = Path("local/hosted.js")
PROXY_PATH = Path(".herenow/proxy.json")
DATA_PATH = Path(".herenow/data.json")
EXPECTED_CONFIG = {}
PROVIDER_URL = "http://cd3c21307c36.vportalu.net/api/v1/"
EPG_API_URL = "https://ottplay-epg-api.igw-2560801.workers.dev/epg/v1"
ARTWORK_UPSTREAM_URL = "http://hls-proxy.2560801.xyz:9999/logos/"  # NOSONAR(S5332) HTTP-only logo host, proxied through the same-origin HTTPS route
ARTWORK_ROUTE_PATH = "/vportal/artwork/hls-proxy-2560801/logos/"
ARTWORK_PROBE_FILE = "rentv-hd.png"
ARTWORK_ACCEPT = "image/png,image/jpeg,image/gif,image/webp"
ARTWORK_RATE_LIMIT = "72000/hour/ip"
ARTWORK_ROUTE_PATTERN = re.compile(r"^/vportal/artwork/[a-z0-9-]+(?:/[a-z0-9-]+)+/$")
ARTWORK_FILE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]*\.(?:png|jpe?g|gif|webp)$", re.IGNORECASE)
CONTROL_RUNTIME_PATH = Path("dist/control-transport.js")
# Canonical authenticated API and the public, credential-free native entry point.
CONTROL_API_BASE = "https://www.2560801.xyz/ott-control"
CONTROL_PUBLIC_DISCOVERY_URL = "https://player.ottplay.here.now/ott-control/api/discovery"
CONTROL_DISCOVERY_SHA256 = "0a3bf94cadba71fdd02af4783574ea4690de2839a3eaa05a2bea18a715eb2e4d"
CONTROL_DISCOVERY_PATH = Path("local/control-discovery." + CONTROL_DISCOVERY_SHA256 + ".json")
CONTROL_DISCOVERY_PATTERN = re.compile(r"local/control-discovery\.([0-9a-f]{64})\.json")
MAX_DISCOVERY_BYTES = 8192
CONTROL_DISCOVERY_URL = "https://player.ottplay.here.now/" + CONTROL_DISCOVERY_PATH.as_posix()
CONTROL_DISCOVERY_SCRIPT = "window.__OTT_CONTROL_DISCOVERY_URL__ = " + json.dumps(CONTROL_DISCOVERY_URL) + ";\n"
CONTROL_DISCOVERY_CAPABILITY = re.compile(
    rb"(?<![A-Za-z0-9_$.])window\.__OTT_CONTROL_DISCOVERY_VERSION__\s*=\s*1(?=\s*(?:[;,}]|$))"
)
EPG_SERVER_CAPABILITY = re.compile(
    rb"(?<![A-Za-z0-9_$.])window\.__OTT_HOSTED_EPG_SERVER_VERSION__\s*=\s*1(?=\s*(?:[;,}]|$))"
)
HOSTED_CONFIG = {
    "version": 1,
    "controlTransport": {
        "version": 1,
        "endpoint": "/ott-control/api/device-transport",
        "bases": ["https://player.ottplay.here.now/ott-control", "https://www.2560801.xyz/ott-control"],
    },
    "epg": {
        "mode": "server",
        "apiBase": "/epg/v1",
        "sourceId": "epg-one",
        "serverWorkerUrl": "/hosted/epg-server.js",
        "diagnosticsUrl": "/hosted/epg-diagnostics.js",
        "source": "https://cdn.epg.one/epg2.xml.gz",
        "workerUrl": "/hosted/epg-worker.js",
        "refreshMs": 7200000,
    },
    "swop": {
        "transport": "herenow",
        "collection": "swop_pairs",
        "entryUrl": "/swop-input/",
    },
    "vportal": {"routes": [{"upstream": PROVIDER_URL, "path": "/vportal/provider-1"}]},
    "artwork": {
        "routes": [
            {"upstream": ARTWORK_UPSTREAM_URL, "path": ARTWORK_ROUTE_PATH}
        ]
    },
    "stalker": {
        "routes": [
            {
                "upstream": "http://vpn.vivioelectronics.top/server/load.php",
                "path": "/stalker/provider-1"
            },
            {
                "upstream": "http://nk.team-tx.st/server/load.php",
                "path": "/stalker/provider-2"
            },
            {
                "upstream": "http://z1.babo01.com:8080/server/load.php",
                "path": "/stalker/provider-3"
            }
        ]
    }
}
EXPECTED_PROXY = {
    "proxies": {
        "/ott-control/api/discovery": {
            "upstream": CONTROL_API_BASE + "/api/discovery",
            "method": "GET",
            "headers": {"Accept": "application/json", "User-Agent": "OTT-play-control-discovery/1.0"},
            "rateLimit": "1200/hour/ip",
        },
        "/ott-control/api/device-transport": {
            "upstream": "https://www.2560801.xyz/ott-control/api/device-transport",
            "method": "POST",
            "headers": {"Content-Type": "application/json", "Accept": "application/json"},
            "rateLimit": "72000/hour/ip",
        },
        "/epg/v1/match": {
            "upstream": EPG_API_URL + "/match",
            "method": "POST",
            "headers": {"Content-Type": "application/json", "Accept": "application/json"},
            "rateLimit": "1200/hour/ip",
        },
        "/epg/v1/programmes": {
            "upstream": EPG_API_URL + "/programmes",
            "method": "GET",
            "headers": {"Accept": "application/json"},
            "rateLimit": "7200/hour/ip",
        },
        "/vportal/provider-1": {
            "upstream": PROVIDER_URL,
            "method": "POST",
            "headers": {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "OTT-play-FOSS/1.0",
            },
            "rateLimit": "1200/hour/ip",
        },
        ARTWORK_ROUTE_PATH + "*": {
            "upstream": ARTWORK_UPSTREAM_URL,
            "method": "GET",
            "headers": {"Accept": ARTWORK_ACCEPT},
            "rateLimit": ARTWORK_RATE_LIMIT,
        },
        "/stalker/provider-1": {
            "upstream": "https://ottplay-stalker-api.igw-2560801.workers.dev/stalker/provider-1",
            "method": "POST",
            "headers": {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-OTT-Stalker-Relay": "${OTT_STALKER_PROVIDER_1}"
            },
            "rateLimit": "12000/hour/ip"
        },
        "/stalker/provider-2": {
            "upstream": "https://ottplay-stalker-api.igw-2560801.workers.dev/stalker/provider-2",
            "method": "POST",
            "headers": {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-OTT-Stalker-Relay": "${OTT_STALKER_PROVIDER_2}"
            },
            "rateLimit": "12000/hour/ip"
        },
        "/stalker/provider-3": {
            "upstream": "https://ottplay-stalker-api.igw-2560801.workers.dev/stalker/provider-3",
            "method": "POST",
            "headers": {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-OTT-Stalker-Relay": "${OTT_STALKER_PROVIDER_3}"
            },
            "rateLimit": "12000/hour/ip"
        }
    },
}
EXPECTED_DATA = {
    "collections": {
        "swop_pairs": {
            "fields": {
                "v": {"type": "integer", "required": True, "minimum": 1, "maximum": 1},
                "offer": {"type": "string", "maxLength": 6500, "default": ""},
                "reply": {"type": "string", "maxLength": 6500, "default": ""},
                "ack": {"type": "string", "maxLength": 1000, "default": ""},
            },
            "access": {"read": "public", "insert": "public", "update": "public", "delete": "public"},
            "publicMutation": "open",
            "rateLimit": "1800/hour/ip",
        },
    },
}
def hosted_profile(config):
    script = "window.__OTTPLAY_HOSTED__ = " + json.dumps(config, indent=2) + ";\n"
    upstream = '        "upstream": "' + ARTWORK_UPSTREAM_URL + '",\n'
    if script.count(upstream) != 1:
        raise SystemExit("Hosted public configuration must carry one reviewed artwork upstream")
    comment = " // NOSONAR HTTP-only logo host, proxied through the same-origin HTTPS route\n"
    return script.replace(upstream, upstream[:-1] + comment, 1)


HOSTED_SCRIPT = hosted_profile(HOSTED_CONFIG) + CONTROL_DISCOVERY_SCRIPT
BOOTSTRAP_TAG = '<script src="/local/hosted.js"></script>'
GRAPH_PATH = Path("hosted-runtime")
WORKER_IMPORTS = (
    "../js/runtime-polyfills.js", "../js/ottplay-core.js", "pako-inflate.js", "sax.js",
)
WORKER_HEADER = ("importScripts(" + ", ".join(json.dumps(path) for path in WORKER_IMPORTS) + ");\n").encode()
GRAPH_ASSETS = (
    Path("hosted/epg-worker.js"),
    Path("hosted/pako-inflate.js"),
    Path("hosted/sax.js"),
    Path("js/runtime-polyfills.js"),
    Path("js/ottplay-core.js"),
    Path("hosted/epg-server.js"),
    Path("hosted/epg-diagnostics.js"),
)
REQUIRED_RUNTIME_ASSETS = (
    CONTROL_RUNTIME_PATH,
    *GRAPH_ASSETS,
    Path("swop-input/index.html"),
    Path("swop-input/app.js"),
)


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON key")
        result[name] = value
    return result


def _regular_file(directory, relative, label):
    root = Path(directory)
    path = root / relative
    if root.is_symlink() or any((root / parent).is_symlink() for parent in relative.parents):
        raise SystemExit(f"{label} must not use symlink directories")
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"{label} is missing or is not a regular file")
    return path


def _read_json(directory, relative, label):
    path = _regular_file(directory, relative, label)
    if path.stat().st_size > 8192:
        raise SystemExit(f"{label} is too large")
    try:
        return json.loads(path.read_text(), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError):
        raise SystemExit(f"{label} must contain valid JSON without duplicate keys") from None


def validate_control_discovery(raw, digest):
    """Accept only bounded public descriptors whose immutable name binds bytes."""
    if not 0 < len(raw) <= MAX_DISCOVERY_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Control discovery size or content digest is invalid")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError):
        raise ValueError("Control discovery must contain valid JSON without duplicate keys") from None
    if (not isinstance(value, dict) or set(value) != {"version", "servers"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["servers"], list) or len(value["servers"]) > 16):
        raise ValueError("Control discovery must contain version 1 and at most 16 servers")
    ids, addresses = set(), set()
    dns_label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    for server in value["servers"]:
        if (not isinstance(server, dict) or set(server) != {"id", "domain", "address"}
                or not all(isinstance(item, str) for item in server.values())):
            raise ValueError("Control discovery servers must contain only id, domain and address")
        identifier, domain, address = (server[key] for key in ("id", "domain", "address"))
        if (len(domain) > 253 or len(identifier) > 254
                or not re.fullmatch(dns_label + r"(?:\." + dns_label + r")+", domain)
                or not re.fullmatch(dns_label + r"\._ottplay-ctrl\._tcp\." + re.escape(domain) + r"\.", identifier)):
            raise ValueError("Control discovery ID or domain is not a canonical DNS-SD descriptor")
        if not 0 < len(address) <= 1024 or re.search(r"[^\x21-\x7e]", address):
            raise ValueError("Control discovery address is not a public HTTPS base")
        try:
            url = urlsplit(address)
            host, port = url.hostname or "", url.port
        except ValueError:
            raise ValueError("Control discovery address is not a public HTTPS base") from None
        if (url.scheme != "https" or url.username is not None or url.password is not None
                or url.query or url.fragment or "?" in address or "#" in address
                or not re.fullmatch(dns_label + r"(?:\." + dns_label + r")+", host)
                or host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".home.arpa"))
                or (port is not None and not 1 <= port <= 65535)
                or url.netloc != host + (":" + str(port) if port is not None else "")
                or not re.fullmatch(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*", url.path)
                or any(part in (".", "..") for part in url.path.split("/"))):
            raise ValueError("Control discovery address is not a public HTTPS base")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and not ip.is_global:
            raise ValueError("Control discovery address must not expose a private IP")
        if ip is None and re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", host.rsplit(".", 1)[-1]):
            raise ValueError("Control discovery address must not use an alternate numeric IP spelling")
        if identifier in ids or address in addresses:
            raise ValueError("Control discovery contains duplicate servers")
        ids.add(identifier)
        addresses.add(address)
    canonical = (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode()
    if raw != canonical:
        raise ValueError("Control discovery must use canonical sorted UTF-8 JSON")
    return value


def verify_control_discovery(directory):
    path = _regular_file(directory, CONTROL_DISCOVERY_PATH, "Control discovery manifest")
    if path.stat().st_size > MAX_DISCOVERY_BYTES:
        raise SystemExit("Control discovery manifest is too large")
    manifests = {entry.name for entry in path.parent.iterdir() if entry.name.startswith("control-discovery")}
    if manifests != {CONTROL_DISCOVERY_PATH.name}:
        raise SystemExit("Stock control discovery contains unexpected manifests")
    try:
        validate_control_discovery(path.read_bytes(), CONTROL_DISCOVERY_SHA256)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


def runtime_graph(directory):
    """Hash the exact release bytes plus their fixed paths, without rewriting JS."""
    contents = {}
    digest = hashlib.sha256(b"ottplay-hosted-runtime-v1\0")
    for relative in GRAPH_ASSETS:
        data = _regular_file(directory, relative, "Hosted runtime asset " + relative.as_posix()).read_bytes()
        if not data:
            raise SystemExit("Hosted runtime asset must not be empty: " + relative.as_posix())
        contents[relative] = data
        digest.update(relative.as_posix().encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    worker = contents[GRAPH_ASSETS[0]]
    # The release builder emits this literal first statement. A changed loader
    # needs review, not a best-effort guess about its relative dependencies.
    if not worker.startswith(WORKER_HEADER) or b"importScripts" in worker[len(WORKER_HEADER):]:
        raise SystemExit("Hosted worker import graph differs from the reviewed literal imports")
    if b"importScripts" in contents[Path("hosted/epg-server.js")]:
        raise SystemExit("Hosted server worker must be self-contained without imported dependencies")
    diagnostics = contents[Path("hosted/epg-diagnostics.js")]
    if re.search(rb"\b(?:importScripts\b|require\s*\(|import\s*[\"\'({*]|import\s+[A-Za-z_$]|export\s)", diagnostics):
        raise SystemExit("Hosted diagnostics UI must be self-contained without imported dependencies")
    return digest.hexdigest(), contents


def staged_hosted_script(graph):
    config = json.loads(json.dumps(HOSTED_CONFIG))
    config["epg"]["workerUrl"] = "/" + (GRAPH_PATH / graph / GRAPH_ASSETS[0]).as_posix()
    config["epg"]["serverWorkerUrl"] = "/" + (GRAPH_PATH / graph / "hosted/epg-server.js").as_posix()
    config["epg"]["diagnosticsUrl"] = "/" + (GRAPH_PATH / graph / "hosted/epg-diagnostics.js").as_posix()
    return hosted_profile(config) + CONTROL_DISCOVERY_SCRIPT


def bootstrap_tag(script):
    digest = hashlib.sha256(script.encode()).hexdigest()
    return '<script src="/local/hosted.js?v=' + digest + '"></script>'


def control_bootstrap_tag(directory):
    runtime = _regular_file(directory, CONTROL_RUNTIME_PATH, "Hosted control runtime")
    raw = runtime.read_bytes()
    if not re.search(rb"__OTT_CONTROL_TRANSPORT_VERSION__\s*=\s*1\b", raw):
        raise SystemExit("Hosted control requires its version 1 transport runtime")
    digest = hashlib.sha256(raw).hexdigest()
    return '<script src="/' + CONTROL_RUNTIME_PATH.as_posix() + '?v=' + digest + '"></script>'


class _BootstrapParser(HTMLParser):
    # Bootstrap validation assumes scripting is enabled. Tags inside HTML
    # raw-text/RCDATA containers (including noscript) cannot execute scripts.
    CDATA_CONTENT_ELEMENTS = HTMLParser.CDATA_CONTENT_ELEMENTS + (
        "title", "textarea", "xmp", "iframe", "noembed", "noframes", "noscript",
    )

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.parents = []

    def handle_starttag(self, tag, attrs):
        # HTML plaintext consumes the rest of the document, even an apparent
        # </plaintext>. Reject it instead of treating it as closable raw text.
        if tag == "plaintext":
            raise SystemExit("Hosted bootstrap document must not contain plaintext")
        if tag == "script":
            self.scripts.append((self.get_starttag_text(), tuple(self.parents)))
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.parents.append(tag)

    def handle_endtag(self, tag):
        if tag in self.parents:
            position = len(self.parents) - 1 - self.parents[::-1].index(tag)
            # A template is an inert scope; </head> inside it cannot close the
            # active document's head and make a subsequent inert script active.
            if "template" not in self.parents[position + 1:]:
                self.parents = self.parents[:position]

    def handle_startendtag(self, tag, attrs):
        # HTML ignores the slash on non-void elements: <template/> stays open.
        # HTMLParser's default instead synthesizes an end tag, hiding inert
        # containers from the ancestry check. Restore normal raw-text handling
        # too, since HTMLParser skips that setup for its start-end callback.
        self.handle_starttag(tag, attrs)
        if tag in self.CDATA_CONTENT_ELEMENTS:
            self.set_cdata_mode(tag)


def _verify_bootstrap_document(document, tag):
    parser = _BootstrapParser()
    parser.feed(document)
    if (document.count("local/hosted.js") != 1 or not parser.scripts or
            parser.scripts[0][0] != tag[:-9] or document.count(tag) != 1 or
            parser.scripts[0][1] not in {("html", "head"), ("head",)}):
        raise SystemExit("Hosted bootstrap must load the hashed local/hosted.js synchronously before all player scripts")


def verify_hosted_bootstrap(directory, script):
    path = _regular_file(directory, Path("index.html"), "Hosted bootstrap")
    document = path.read_text()
    _verify_bootstrap_document(document, bootstrap_tag(script))
    tag = control_bootstrap_tag(directory)
    parser = _BootstrapParser()
    parser.feed(document)
    if (document.count(CONTROL_RUNTIME_PATH.as_posix()) != 1 or len(parser.scripts) < 2
            or parser.scripts[1][0] != tag[:-9]
            or parser.scripts[1][1] not in {("html", "head"), ("head",)}):
        raise SystemExit("Hosted control runtime must load synchronously after the profile")


def verify_runtime_graph(directory, graph, contents):
    root = Path(directory) / GRAPH_PATH
    if root.is_symlink() or not root.is_dir():
        raise SystemExit("Hosted runtime graph is missing or unsafe")
    expected = set()
    for relative, data in contents.items():
        target = Path(graph) / relative
        expected.add(target)
        expected.update(parent for parent in target.parents if parent != Path("."))
        path = _regular_file(directory, GRAPH_PATH / target, "Hosted runtime graph asset")
        if path.read_bytes() != data:
            raise SystemExit("Hosted runtime graph asset differs from the release bytes")
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise SystemExit("Hosted runtime graph must not contain symlinks")
        actual.add(path.relative_to(root))
    if actual != expected:
        raise SystemExit("Hosted runtime graph contains unexpected files or directories")


def verify_artwork_routes(config=None, manifest=None):
    """Bind every hosted image directory to one reviewed read-only proxy prefix."""
    config = HOSTED_CONFIG if config is None else config
    manifest = EXPECTED_PROXY if manifest is None else manifest
    routes = config.get("artwork", {}).get("routes")
    if not isinstance(routes, list) or not routes:
        raise SystemExit("Hosted artwork routes are missing")
    expected = {}
    for route in routes:
        if (not isinstance(route, dict) or set(route) != {"upstream", "path"}
                or not isinstance(route["path"], str)
                or not ARTWORK_ROUTE_PATTERN.fullmatch(route["path"])
                or route["path"] + "*" in expected):
            raise SystemExit("Hosted artwork route must name a fixed /vportal/artwork/ directory")
        parsed = urlsplit(route["upstream"])
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or not parsed.path.endswith("/") or parsed.path == "/"):
            raise SystemExit("Hosted artwork upstream must be an HTTP(S) image directory")
        expected[route["path"] + "*"] = route
    proxies = manifest.get("proxies", {})
    artwork_keys = {key for key in proxies if key.startswith("/vportal/artwork/")}
    if artwork_keys != set(expected):
        raise SystemExit("Hosted artwork routes must match their fixed proxy prefixes")
    for key, route in expected.items():
        proxy = proxies[key]
        if (not isinstance(proxy, dict)
                or set(proxy) != {"upstream", "method", "headers", "rateLimit"}
                or proxy.get("upstream") != route["upstream"]
                or proxy.get("method") != "GET"
                or proxy.get("headers") != {"Accept": ARTWORK_ACCEPT}
                or proxy.get("rateLimit") != ARTWORK_RATE_LIMIT):
            raise SystemExit("Hosted artwork proxy route must be a fixed read-only image directory")
    if not ARTWORK_FILE_PATTERN.fullmatch(ARTWORK_PROBE_FILE):
        raise SystemExit("Hosted artwork probe must name a single raster image file")


def verify_swop(directory, *, template=False):
    verify_control_discovery(directory)
    if _read_json(directory, CONFIG_PATH, "SWOP public configuration") != EXPECTED_CONFIG:
        raise SystemExit("SWOP public configuration must be empty; the hosted profile selects Site Data")
    if _read_json(directory, PROXY_PATH, "SWOP proxy manifest") != EXPECTED_PROXY:
        raise SystemExit("SWOP proxy manifest must contain only the approved exact EPG and VPortal routes without credentials")
    if _read_json(directory, DATA_PATH, "SWOP Site Data manifest") != EXPECTED_DATA:
        raise SystemExit("SWOP Site Data manifest must match the reviewed encrypted pairing schema")
    hosted = _regular_file(directory, HOSTED_PATH, "Hosted public configuration")
    if template:
        verify_artwork_routes()
        script = HOSTED_SCRIPT
        graph_path = Path(directory) / GRAPH_PATH
        index = Path(directory) / "index.html"
        if graph_path.exists() or graph_path.is_symlink() or index.exists() or index.is_symlink():
            raise SystemExit("Hosted template must not contain a staged runtime graph or bootstrap")
    else:
        graph, contents = runtime_graph(directory)
        verify_runtime_graph(directory, graph, contents)
        script = staged_hosted_script(graph)
    if hosted.read_bytes() != script.encode():
        raise SystemExit("Hosted public configuration must match the reviewed server EPG, SWOP, VPortal and control discovery profile")
    if {path.name for path in (Path(directory) / ".herenow").iterdir()} != {"proxy.json", "data.json"}:
        raise SystemExit("SWOP proxy manifest directory contains unexpected publication controls")
    if not template:
        verify_hosted_bootstrap(directory, script)


def verify_swop_runtime(directory):
    """Reject older bundles before enabling this installation's hosted protocol."""
    runtime = _regular_file(directory, Path("dist/player.js"), "SWOP relay requires a compatible dist/player.js release bundle")
    script = runtime.read_bytes()
    if b"hosted-profile-v1" not in script or b"ottplay.swop.v2" not in script:
        raise SystemExit("SWOP relay requires a player release with hosted-profile-v1 and encrypted Site Data pairing support")
    # Compatibility tripwire for a trusted, immutable release artifact. Actual
    # execution and discovery behavior are checked by browser acceptance.
    if not CONTROL_DISCOVERY_CAPABILITY.search(script):
        raise SystemExit("Hosted control discovery requires a version 1 release capability marker")
    if not EPG_SERVER_CAPABILITY.search(script):
        raise SystemExit("Hosted server EPG requires a version 1 release capability marker")
    if not re.search(rb"(?<![A-Za-z0-9_$.])window\.__OTT_CONTROL_TRANSPORT_CLIENT_VERSION__\s*=\s*1(?=\s*(?:[;,}]|$))", script):
        raise SystemExit("Hosted control requires a version 1 client transport")
    for relative in REQUIRED_RUNTIME_ASSETS:
        path = _regular_file(directory, relative, "Hosted runtime asset " + relative.as_posix())
        if not path.stat().st_size:
            raise SystemExit("Hosted runtime asset must not be empty: " + relative.as_posix())
    runtime_graph(directory)


def stage_swop(directory, source):
    """Stage repository-owned config and load it before the upstream bootstrap."""
    directory, source = Path(directory), Path(source)
    verify_swop(source, template=True)
    for relative in (CONFIG_PATH, HOSTED_PATH, CONTROL_DISCOVERY_PATH, Path(".herenow"), GRAPH_PATH):
        target = directory / relative
        if target.exists() or target.is_symlink():
            raise SystemExit("Player archive conflicts with the repository-owned SWOP configuration")
    local = directory / "local"
    if directory.is_symlink() or local.is_symlink() or (local.exists() and not local.is_dir()):
        raise SystemExit("Player archive has an unsafe SWOP configuration directory")
    if local.exists() and any(path.name.startswith("control-discovery") for path in local.iterdir()):
        raise SystemExit("Player archive conflicts with repository-owned control discovery")
    index = _regular_file(directory, Path("index.html"), "Hosted bootstrap")
    document = index.read_text()
    head = re.search(r"<head(?:\s[^>]*)?>", document, re.IGNORECASE)
    if not head or "local/hosted.js" in document or "__OTTPLAY_HOSTED__" in document:
        raise SystemExit("Hosted bootstrap requires an unmodified HTML head")
    graph, contents = runtime_graph(directory)
    script = staged_hosted_script(graph)
    document = document[:head.end()] + "\n        " + bootstrap_tag(script) + control_bootstrap_tag(directory) + document[head.end():]
    _verify_bootstrap_document(document, bootstrap_tag(script))
    for relative, data in contents.items():
        target = directory / GRAPH_PATH / graph / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for relative in (CONFIG_PATH, CONTROL_DISCOVERY_PATH, PROXY_PATH, DATA_PATH):
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, target)
    (directory / HOSTED_PATH).write_bytes(script.encode())
    index.write_text(document)
    verify_swop(directory)


if __name__ == "__main__":
    runtime = len(sys.argv) == 3 and sys.argv[2] == "--runtime"
    verify_swop(Path(sys.argv[1]), template=not runtime)
    if runtime:
        verify_swop_runtime(Path(sys.argv[1]))
    print("SWOP endpoint configuration verified")
