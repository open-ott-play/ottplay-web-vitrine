#!/usr/bin/env python3
"""Create a publication copy retaining owner-verified immutable runtime URLs.

Only owner GET requests are made. The stock release stage remains unchanged;
no caller-supplied receipt can authorize extra files or bypass its strict checks.
"""
import argparse
import hashlib
import json
import os
import ssl
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import time
from urllib import error, parse, request

from demo_media import verify_demo
from msx import verify_msx
from swop import (CONTROL_DISCOVERY_PATH, CONTROL_DISCOVERY_PATTERN, MAX_DISCOVERY_BYTES,
                  GRAPH_ASSETS, GRAPH_PATH, runtime_graph, validate_control_discovery,
                  verify_swop, verify_swop_runtime)



def https_handler():
    """Retain platform verification; optionally require stronger OpenSSL keys."""
    context = ssl.create_default_context()
    context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
    level = os.environ.get("OTTPLAY_TLS_SECURITY_LEVEL")
    if level is not None:
        if level not in ("2", "3", "4", "5"):
            raise ValueError("OTTPLAY_TLS_SECURITY_LEVEL must be 2, 3, 4 or 5")
        # Raise strength without widening a host-selected cipher allowlist.
        if int(level) > context.security_level:
            ciphers = ":".join(cipher["name"] for cipher in context.get_ciphers()
                               if cipher["protocol"] != "TLSv1.3")
            context.set_ciphers(ciphers + ":@SECLEVEL=" + level)
    return request.HTTPSHandler(context=context)


ROOT = Path(__file__).resolve().parents[1]
MAX_FILES = 2000
MAX_GRAPHS = 32
MAX_DISCOVERIES = 16
MAX_FILE_BYTES = 2_000_000
MAX_GRAPH_BYTES = 8_000_000
MAX_TOTAL_BYTES = 32_000_000
MAX_INVENTORY_BYTES = 4_000_000
JS_MIME = "text/javascript; charset=utf-8"
JSON_MIME = "application/json; charset=utf-8"
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, "Owner JSON contains duplicate keys")
        result[name] = value
    return result


def decode_json(raw):
    try:
        return json.loads(raw, object_pairs_hook=unique_object)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Owner response is not unique valid JSON") from exc


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OwnerReader:
    """Never forward owner authorization to a redirect or public asset host."""
    def __init__(self, workspace, slug, key):
        require(TOKEN.fullmatch(workspace) and TOKEN.fullmatch(slug), "Invalid owner workspace or slug")
        require(isinstance(key, str) and key and not any(ord(char) < 33 or ord(char) > 126 for char in key),
                "Missing or invalid here.now credentials")
        self.base = "https://here.now/api/v1/publish/" + slug
        self.headers = {"Authorization": "Bearer " + key, "X-HereNow-Account": workspace,
                        "X-HereNow-Client": "ottplay-web-vitrine/retain-runtime"}
        self.opener = request.build_opener(NoRedirect, https_handler())

    def __call__(self, suffix, limit=MAX_INVENTORY_BYTES):
        require(suffix in ("", "/files", "/files/.herenow/proxy.json")
                or suffix in DEMO_MIME_ENDPOINTS
                or suffix.startswith("/files/hosted-runtime/")
                or (suffix.startswith("/files/") and CONTROL_DISCOVERY_PATTERN.fullmatch(suffix[7:])),
                "Unexpected owner endpoint")
        url = self.base + suffix
        for attempt in range(3):
            try:
                # Proxy handlers mutate Request transport state. Rebuild it so
                # each retry starts with the same HTTPS URL and owner headers.
                req = request.Request(url, headers=self.headers, method="GET")
                with self.opener.open(req, timeout=30) as response:
                    require(response.status == 200 and response.geturl() == req.full_url, "Owner request redirected or failed")
                    raw = response.read(limit + 1)
            except (error.URLError, OSError, ValueError) as exc:
                timed_out = isinstance(exc, TimeoutError) or (
                    isinstance(exc, error.URLError) and not isinstance(exc, error.HTTPError)
                    and isinstance(exc.reason, TimeoutError))
                if not timed_out or attempt == 2:
                    # Response bodies/headers and exception details may include
                    # credentials. Keep them out of diagnostics and receipts.
                    raise ValueError("Owner request failed or was redirected") from None
            else:
                require(len(raw) <= limit, "Owner response exceeds its size bound")
                return raw
            # Re-read the same owner URL from byte zero. A partial body never
            # reaches the verifier. Sleep outside the exception handler so an
            # interruption cannot reveal the original exception through context.
            time.sleep(0.25 * (attempt + 1))


def checked_metadata(reader, expected_version, slug):
    metadata = decode_json(reader("", MAX_INVENTORY_BYTES))
    require(isinstance(metadata, dict) and metadata.get("slug") == slug
            and metadata.get("currentVersionId") == expected_version
            and "pendingVersionId" in metadata and metadata["pendingVersionId"] is None,
            "Owner version changed or has a pending publication")
    return metadata


def owner_inventory(reader, expected_version):
    listing = decode_json(reader("/files", MAX_INVENTORY_BYTES))
    require(isinstance(listing, dict) and listing.get("currentVersionId") == expected_version
            and listing.get("pendingVersionId") is None and isinstance(listing.get("files"), list)
            and 0 < len(listing["files"]) <= MAX_FILES, "Owner inventory version, pending state or size is invalid")
    result = {}
    for item in listing["files"]:
        require(isinstance(item, dict), "Invalid owner file entry")
        name = item.get("path")
        require(isinstance(name, str) and name and not re.search(r"[\\\x00-\x1f\x7f]", name), "Unsafe owner file path")
        path = PurePosixPath(name)
        require(not path.is_absolute() and ".." not in path.parts and path.as_posix() == name and name != "."
                and name not in result, "Unsafe or duplicate owner file path")
        require(type(item.get("size")) is int and 0 <= item["size"] <= 128_000_000
                and isinstance(item.get("hash"), str) and SHA256.fullmatch(item["hash"])
                and isinstance(item.get("contentType"), str) and 0 < len(item["contentType"]) <= 200
                and not re.search(r"[\x00-\x1f\x7f]", item["contentType"]), "Invalid owner file identity")
        result[name] = {key: item[key] for key in ("size", "hash", "contentType")}
    return result


def snapshot(directory):
    require(directory.is_dir() and not directory.is_symlink(), "Stage must be a regular directory")
    files, directories = {}, []
    for path in sorted(directory.rglob("*")):
        name = path.relative_to(directory).as_posix()
        require(not path.is_symlink(), "Stage contains a symlink")
        if path.is_dir():
            directories.append(name)
        else:
            require(path.is_file(), "Stage contains a special file")
            require(path.stat().st_size <= 128_000_000 and len(files) < MAX_FILES, "Stage exceeds its file bounds")
            raw = path.read_bytes()
            files[name] = {"size": len(raw), "hash": sha256(raw)}
    return {"files": files, "directories": directories}


def protected(name):
    return name.startswith((".herenow/", "demo/", "msx/")) or name == "local/swop.json"


def protected_mime(name):
    if name.endswith(".json"):
        return "application/json; charset=utf-8"
    if name.endswith(".m3u8"):
        return "application/vnd.apple.mpegurl"
    if name.endswith(".ts"):
        return "video/mp2t"
    if name.endswith(".mp4"):
        return "video/mp4"
    raise ValueError("Unexpected protected file type")


# This is the one reviewed EPG-origin cutover, not a general reconciliation API.
# Both byte identities and the previously accepted live version are pinned here.
EPG_PROXY_PATH = ".herenow/proxy.json"
EPG_PROXY_FROM_VERSION = "01M4DM24AZAX3JM60BTX7E2T5V"
EPG_PROXY_FROM = {
    "size": 805, "hash": "87550dd655328bc6673319ad08e02bd7522b2578a9e41cd38699ea82f9832c94",
    "contentType": "application/json; charset=utf-8",
}
EPG_PROXY_TO = {
    "size": 853, "hash": "95c077854bc77bdcab4b0c5956e7d3675b5571d2dfb314c222f6e8a789135798",
    "contentType": "application/json; charset=utf-8",
}


# One reviewed hosted-control route addition. Pin the accepted live predecessor;
# this exception cannot modify any other publication control.
CONTROL_PROXY_FROM_VERSION = "01M5TYPGY49B67T3QAW261838X"
CONTROL_PROXY_FROM = EPG_PROXY_TO
CONTROL_PROXY_TO = {
    "size": 1149, "hash": "b6d6f3efd4620a2a83f15775266bc6ef5bad824a2fa32752f6c4853174ca2329",
    "contentType": "application/json; charset=utf-8",
}


# One reviewed discovery GET route addition. Retain every existing transport
# route and pin both complete proxy byte identities to the accepted live owner.
DISCOVERY_PROXY_FROM_VERSION = "01M6HME985RD3JN6T1X5BH0JDG"
DISCOVERY_PROXY_FROM = {
    "size": 2217, "hash": "edba89271adfc29cc9a3ab8b2efa274269c739fb06729e89b6749bb637735294",
    "contentType": "application/json; charset=utf-8",
}
DISCOVERY_PROXY_TO = {
    "size": 2509, "hash": "1db5fd88531bf0e6844c99ba5dd4fcd8f2b6b843c408ff5d6c4e6a45571ca625",
    "contentType": "application/json; charset=utf-8",
}


# The raw-published v1.1.82 site omitted publication controls and retained
# three upstream demo/MSX files. Pin that exact live version, its protected
# inventory, and the reviewed proxy destination; only this migration may
# install the missing controls and restore the reviewed bytes.
HOSTED_PROFILE_FROM_VERSION = "01MAZ7ZS9ZM2PMXM26HXKJDGWW"
HOSTED_PROFILE_MISSING = frozenset((".herenow/proxy.json", ".herenow/data.json", "local/swop.json"))
HOSTED_PROFILE_FROM_OVERRIDES = {
    "demo/pattern.mp4": {
        "size": 1737563,
        "hash": "041fc86259c35791b65898da792a54639b292a00f53baad748c0b622f4643552",
        "contentType": "video/mp4",
    },
    "msx/content.json": {
        "size": 245,
        "hash": "db673e0e8cf3c878be9d193cc86c76816f50e2092880caec288fcf217c438836",
        "contentType": "application/json; charset=utf-8",
    },
    "msx/start.json": {
        "size": 98,
        "hash": "8e98eb3caf3797ff72f84c046a4b569155a442fa485b0a80e6cf42c840947415",
        "contentType": "application/json; charset=utf-8",
    },
}
HOSTED_PROFILE_PROXY_TO = {
    "size": 2778,
    "hash": "1cb1a047341cd52d7ef605596f619a0cf273221a1b34b4c564934ad8c5229920",
    "contentType": "application/json; charset=utf-8",
}


# The reviewed predecessor used file(1) fallback MIME types for these unchanged
# demo bytes. Only this exact owner version may migrate to the publisher's HLS
# types; no caller-provided inventory or broad MIME exception authorizes it.
DEMO_MIME_FROM_VERSION = "01M5NVXM5S6GNY3RFA11WGRJ3H"
DEMO_MIME_FROM = {
    name: {"size": size, "hash": digest,
           "contentType": "text/plain" if name.endswith(".m3u8") else "application/octet-stream"}
    for name, size, digest in (
        ("demo/pattern.m3u8", 475, "7ab79f27e38aea394ea7da8c47424053fd6fcec20ea855b34c68d7a21d93c159"),
        ("demo/pattern0.ts", 142316, "1b9e35c2a644b19577a85eb3fd9493aff4418ba08d1da420994ca9ec7af6f15f"),
        ("demo/pattern1.ts", 165064, "4d6e9da2d65c596189d1bf5eec12a47dc3f38b6a5040330dd9ac1348f188349a"),
        ("demo/pattern2.ts", 142128, "b1ce10aea01f88068a0c17786db0890a85647655d3f6bf8db8cb70df99cf6a16"),
        ("demo/pattern3.ts", 166944, "961b0c2ca1a0f5b4faf582302dede5befbb227b2dc5783ededdf92543ddcc974"),
        ("demo/pattern4.ts", 142692, "a4f36a91fe43109b807795d6fbeb50d478cf980e102cb8b21853ec17c297afb3"),
        ("demo/pattern5.ts", 158672, "b2111c70a229add3342568846978b6e1ad5ec7bc60c1c7fa4e4e4179c39e2dce"),
        ("demo/pattern6.ts", 143068, "7f96ffebd7d9a4a218db29c25e90967cdf5d376b910d0ca0c2527bf1c922197b"),
        ("demo/pattern7.ts", 165816, "2dcd3b82b1beeac2a1efbd4b822dd6989a805b06c3bad38a318dc700f4ea34e9"),
        ("demo/pattern8.ts", 144196, "7b1a779ee9612ac233517cb4ac58773b24be4961132617b6911a3c1a85ab1fe8"),
        ("demo/pattern9.ts", 165440, "ffab56de211c2c4ac2f8a39ab4aba39fe2de305ee02bad37b5659eb5b9546bb2"),
        ("demo/pattern10.ts", 143068, "8ab15f114a109face6aa6404b827817d97884a45876a7393af6faea5824e7b0c"),
        ("demo/pattern11.ts", 158296, "b12e949f10e6d28aff0d5541cd6a5981248c50eef4fe182fd40555c9dcae0ea0"),
    )
}
DEMO_MIME_TO = {name: item | {"contentType": protected_mime(name)} for name, item in DEMO_MIME_FROM.items()}
DEMO_MIME_ENDPOINTS = frozenset("/files/" + name for name in DEMO_MIME_FROM)


def check_protected(stock, owner, expected_version, reader):
    expected = {name: {**item, "contentType": protected_mime(name)}
                for name, item in stock["files"].items() if protected(name)}
    current = {name: item for name, item in owner.items() if protected(name)}
    if expected and expected == current:
        return expected, {}
    approved_demo_mime = (expected_version == DEMO_MIME_FROM_VERSION
                          and {name: current.get(name) for name in DEMO_MIME_FROM} == DEMO_MIME_FROM
                          and {name: expected.get(name) for name in DEMO_MIME_TO} == DEMO_MIME_TO
                          and (current | DEMO_MIME_TO) == expected)
    if approved_demo_mime:
        for name, identity in DEMO_MIME_FROM.items():
            raw = reader("/files/" + name, identity["size"])
            require(len(raw) == identity["size"] and sha256(raw) == identity["hash"],
                    "Reviewed demo MIME predecessor byte digest mismatch")
        return ({name: value for name, value in expected.items() if name not in DEMO_MIME_FROM},
                {name: {"from": identity, "to": DEMO_MIME_TO[name], "reviewedFromVersion": expected_version}
                 for name, identity in DEMO_MIME_FROM.items()})
    if (expected_version == HOSTED_PROFILE_FROM_VERSION
            and HOSTED_PROFILE_MISSING <= set(expected)
            and expected.get(EPG_PROXY_PATH) == HOSTED_PROFILE_PROXY_TO):
        live_from = {name: item for name, item in expected.items()
                     if name not in HOSTED_PROFILE_MISSING}
        live_from.update(HOSTED_PROFILE_FROM_OVERRIDES)
        if current == live_from:
            changed = {name: {"from": current.get(name), "to": expected[name],
                              "reviewedFromVersion": expected_version}
                       for name in sorted(set(current) | set(expected))
                       if current.get(name) != expected.get(name)}
            return {}, changed
    for version, before, after in (
            (EPG_PROXY_FROM_VERSION, EPG_PROXY_FROM, EPG_PROXY_TO),
            (CONTROL_PROXY_FROM_VERSION, CONTROL_PROXY_FROM, CONTROL_PROXY_TO),
            (DISCOVERY_PROXY_FROM_VERSION, DISCOVERY_PROXY_FROM, DISCOVERY_PROXY_TO)):
        approved_cutover = (expected_version == version
                            and current.get(EPG_PROXY_PATH) == before
                            and expected.get(EPG_PROXY_PATH) == after
                            and (current | {EPG_PROXY_PATH: after}) == expected)
        if not approved_cutover:
            continue
        raw = reader("/files/" + EPG_PROXY_PATH, before["size"])
        require(len(raw) == before["size"] and sha256(raw) == before["hash"],
                "Reviewed proxy predecessor byte digest mismatch")
        return ({name: value for name, value in expected.items() if name != EPG_PROXY_PATH},
                {EPG_PROXY_PATH: {"from": before, "to": after,
                                  "reviewedFromVersion": expected_version}})
    require(False, "Owner demo, MSX or publication controls differ from the reviewed stock stage")


def graph_inventory(owner):
    groups = {}
    for name, item in owner.items():
        require(name != "hosted-runtime", "Owner graph root must not be a file")
        if not name.startswith("hosted-runtime/"):
            continue
        parts = name.split("/", 2)
        require(len(parts) == 3 and SHA256.fullmatch(parts[1]), "Invalid retained graph directory")
        groups.setdefault(parts[1], {})[parts[2]] = item
    require(len(groups) <= MAX_GRAPHS, "Retained graph count exceeds its bound")
    expected = {path.as_posix() for path in GRAPH_ASSETS}
    for files in groups.values():
        require(set(files) == expected, "Retained graph must contain exactly seven reviewed paths")
        require(all(0 < item["size"] <= MAX_FILE_BYTES and item["contentType"] == JS_MIME for item in files.values()),
                "Retained graph size or MIME differs from the publisher contract")
        require(sum(item["size"] for item in files.values()) <= MAX_GRAPH_BYTES, "Retained graph exceeds its byte bound")
    require(sum(item["size"] for files in groups.values() for item in files.values()) <= MAX_TOTAL_BYTES,
            "Retained graphs exceed the total byte bound")
    return groups


def checked_graph_union(stock, owner):
    """Bound the final publication before downloading or writing graph files."""
    retained = graph_inventory(owner)
    combined = dict(owner)
    for name, item in stock["files"].items():
        if not name.startswith("hosted-runtime/"):
            continue
        identity = {**item, "contentType": JS_MIME}
        require(name not in owner or owner[name] == identity,
                "Owner graph collides with the new release bytes")
        combined[name] = identity
    graph_inventory(combined)
    return retained


def sorted_graph_digest(directory):
    digest = hashlib.sha256(b"ottplay-hosted-runtime-v1\0")
    for relative in sorted(GRAPH_ASSETS):
        raw = (directory / relative).read_bytes()
        digest.update(relative.as_posix().encode() + b"\0" + str(len(raw)).encode() + b"\0" + raw)
    return digest.hexdigest()


def discovery_inventory(owner):
    manifests = {}
    for name, item in owner.items():
        if not name.startswith("local/control-discovery"):
            continue
        match = CONTROL_DISCOVERY_PATTERN.fullmatch(name)
        require(match is not None, "Invalid retained control discovery path")
        require(0 < item["size"] <= MAX_DISCOVERY_BYTES and item["contentType"] == JSON_MIME,
                "Retained control discovery size or MIME differs from the publisher contract")
        require(item["hash"] == match[1], "Retained control discovery name does not match its digest")
        manifests[name] = item
    require(len(set(manifests) | {CONTROL_DISCOVERY_PATH.as_posix()}) <= MAX_DISCOVERIES,
            "Retained control discovery count exceeds its bound; explicit retirement review is required")
    return manifests


def create_copy(stage, output, receipt, workspace, slug, expected_version, reader=None):
    """Validate stock and owner bytes before adding anything to a private copy."""
    stage, output, receipt = Path(stage), Path(output), Path(receipt)
    require(TOKEN.fullmatch(workspace) and TOKEN.fullmatch(slug) and TOKEN.fullmatch(expected_version),
            "Invalid reviewed owner identity")
    require(not stage.is_symlink(), "Stage must not be a symlink")
    stage = stage.resolve(strict=True)
    output, receipt = output.absolute(), receipt.absolute()
    require(not output.exists() and not output.is_symlink() and not receipt.exists() and not receipt.is_symlink(),
            "Publication copy and receipt must be new paths")
    resolved_output, resolved_receipt = output.resolve(), receipt.resolve()
    require(not resolved_output.is_relative_to(stage) and not stage.is_relative_to(resolved_output)
            and not resolved_receipt.is_relative_to(stage) and not resolved_receipt.is_relative_to(resolved_output)
            and resolved_receipt != resolved_output, "Keep publication copy and receipt outside the stock stage")
    stock = snapshot(stage)
    verify_demo(stage / "demo", ROOT / "demo-media.json")
    verify_msx(stage)
    verify_swop(stage)
    verify_swop_runtime(stage)
    if reader is None:
        key = os.environ.get("HERENOW_API_KEY")
        if not key:
            try:
                key = (Path.home() / ".herenow/credentials").read_text().strip()
            except OSError:
                raise ValueError("Configure here.now credentials before preparing a publication copy") from None
        reader = OwnerReader(workspace, slug, key)
    checked_metadata(reader, expected_version, slug)
    owner = owner_inventory(reader, expected_version)
    preserved, changed_controls = check_protected(stock, owner, expected_version, reader)
    groups = checked_graph_union(stock, owner)
    discoveries = discovery_inventory(owner)
    output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with tempfile.TemporaryDirectory(prefix="ottplay-retained-", dir=output.parent) as temporary:
            cache = Path(temporary)
            graph_records = []
            discovery_records = []
            additions = {}
            addition_sources = {}
            for graph, files in sorted(groups.items()):
                for relative, identity in sorted(files.items()):
                    name = (GRAPH_PATH / graph / relative).as_posix()
                    raw = reader("/files/" + parse.quote(name, safe="/"), identity["size"])
                    require(len(raw) == identity["size"] and sha256(raw) == identity["hash"], "Owner graph byte digest mismatch")
                    target = cache / graph / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                    if name in stock["files"]:
                        require(stock["files"][name] == {key: identity[key] for key in ("size", "hash")},
                                "Owner graph collides with the new release bytes")
                    else:
                        additions[name] = {key: identity[key] for key in ("size", "hash")}
                        addition_sources[name] = target
                canonical_graph, _ = runtime_graph(cache / graph)
                algorithm = "canonical" if graph == canonical_graph else "sorted-path"
                require(graph == canonical_graph or graph == sorted_graph_digest(cache / graph), "Retained graph name does not match its bytes")
                graph_records.append({"graph": graph, "algorithm": algorithm, "files": files})
            for name, identity in sorted(discoveries.items()):
                raw = reader("/files/" + name, identity["size"])
                require(len(raw) == identity["size"], "Owner control discovery byte size mismatch")
                validate_control_discovery(raw, identity["hash"])
                target = cache / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                if name in stock["files"]:
                    require(stock["files"][name] == {key: identity[key] for key in ("size", "hash")},
                            "Owner control discovery collides with the new release bytes")
                else:
                    additions[name] = {key: identity[key] for key in ("size", "hash")}
                    addition_sources[name] = target
                discovery_records.append({"path": name, **identity})
            checked_metadata(reader, expected_version, slug)
            require(owner_inventory(reader, expected_version) == owner, "Owner inventory changed during retention")
            require(snapshot(stage) == stock, "Stock stage changed during retention")
            output.mkdir(mode=0o700)
            created = True
            shutil.copytree(stage, output, dirs_exist_ok=True)
            output.chmod(0o700)
            for name in additions:
                target = output / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(addition_sources[name].read_bytes())
            final = snapshot(output)
            expected_dirs = set(stock["directories"])
            for name in additions:
                expected_dirs.update(parent.as_posix() for parent in PurePosixPath(name).parents if str(parent) != ".")
            require(final["files"] == stock["files"] | additions and set(final["directories"]) == expected_dirs,
                    "Publication copy differs from stock plus attested graph additions and discovery manifests")
            require(snapshot(stage) == stock, "Stock stage changed while copying")
            checked_metadata(reader, expected_version, slug)
            evidence = {"schema": 1, "workspace": workspace, "slug": slug, "expectedVersionId": expected_version,
                        "source": str(stage), "publicationCopy": str(output), "stockSha256": sha256(canonical(stock)),
                        "ownerInventorySha256": sha256(canonical(owner)), "publicationSha256": sha256(canonical(final)),
                        "stockUnchanged": True, "exactUnionVerified": True, "protectedFiles": preserved,
                        "changedPublicationControls": changed_controls,
                        "graphs": graph_records, "discoveryManifests": discovery_records,
                        "addedFiles": additions, "files": final["files"]}
            receipt.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                json.dump(evidence, stream, indent=2, sort_keys=True)
                stream.write("\n")
            return evidence
    except BaseException:
        if created:
            shutil.rmtree(output)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--workspace", default="ottplay")
    parser.add_argument("--slug", default="liminal-sketch-vv8r")
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    try:
        evidence = create_copy(args.stage, args.output, args.receipt, args.workspace, args.slug, args.expected_version)
    except (ValueError, OSError, SystemExit) as exc:
        parser.exit(1, f"Publication copy refused: {exc}\n")
    print(json.dumps({"publicationCopy": evidence["publicationCopy"], "receipt": str(args.receipt.absolute()),
                      "addedFiles": len(evidence["addedFiles"]), "publicationSha256": evidence["publicationSha256"],
                      "changedPublicationControls": evidence["changedPublicationControls"]}))


if __name__ == "__main__":
    main()
