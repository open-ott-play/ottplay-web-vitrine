#!/usr/bin/env python3
"""Accept a compact stable envelope by projecting its authenticated RC manifest.

A compact stable release ships a schema-2 manifest that only describes the
shipped payloads and binds the complete schema-1 RC by its raw digest. This
module never trusts that reference on its own: the caller supplies the RC bytes
it independently authenticated, and the projection here must match the stable
manifest exactly.
"""
import hashlib
import json
import re

KIND = "rc-payloads-v1"
MAX_BYTES = 2_000_000
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}\Z", re.ASCII)
RECEIPT = re.compile(r"release-inputs-[A-Za-z0-9._-]+\.json\Z", re.ASCII)
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z", re.ASCII)
SHA = re.compile(r"[a-f0-9]{40}\Z", re.ASCII)
SHA256 = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
FIELDS = {"schema", "kind", "repository", "version", "channel", "tag", "source_sha", "assets", "rc_evidence"}
REFERENCE_FIELDS = {"tag", "manifest_sha256", "source_sha", "run_id", "run_attempt"}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def _pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "Duplicate stable manifest field: " + key)
        result[key] = value
    return result


def _constant(_value):
    raise SystemExit("Invalid stable manifest number")


def parse(raw, repository, tag):
    """Read a bounded closed schema-2 envelope without following its reference."""
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_BYTES, "Invalid stable manifest size")
    try:
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise SystemExit("Invalid stable manifest JSON") from None
    require(isinstance(value, dict) and set(value) == FIELDS
            and type(value.get("schema")) is int and value["schema"] == 2 and value.get("kind") == KIND,
            "Unsupported stable manifest schema or fields")
    require(value["repository"] == repository, "Stable manifest repository mismatch")
    require(_match(VERSION, value["version"]) and value["channel"] == "stable"
            and value["tag"] == tag == "v" + value["version"], "Stable manifest tag/version mismatch")
    require(_match(SHA, value["source_sha"]), "Invalid stable manifest source")
    _assets(value["assets"])
    reference = value["rc_evidence"]
    require(isinstance(reference, dict) and set(reference) == REFERENCE_FIELDS,
            "Invalid stable manifest RC reference fields")
    require(isinstance(reference["tag"], str)
            and re.fullmatch(r"v" + re.escape(value["version"]) + r"-rc\.[1-9]\d*", reference["tag"], re.ASCII),
            "Stable manifest RC tag/version mismatch")
    require(reference["source_sha"] == value["source_sha"] and _match(SHA256, reference["manifest_sha256"]),
            "Stable manifest RC source or digest mismatch")
    for key in ("run_id", "run_attempt"):
        require(type(reference[key]) is int and reference[key] > 0,
                "Invalid stable manifest RC " + key)
    return value


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _assets(assets):
    require(isinstance(assets, list) and assets, "Stable manifest contains no assets")
    names = set()
    for item in assets:
        require(isinstance(item, dict) and set(item) == {"name", "size", "sha256"},
                "Invalid stable manifest asset fields")
        name = item["name"]
        require(_match(NAME, name) and name.casefold() != "release-manifest.json",
                "Unsafe stable manifest asset name")
        require(name.casefold() not in names, "Duplicate stable manifest asset name")
        names.add(name.casefold())
        require(type(item["size"]) is int and item["size"] >= 0, "Invalid stable manifest asset size")
        require(_match(SHA256, item["sha256"]), "Invalid stable manifest asset checksum")
    return assets


def project(candidate, candidate_raw):
    """Derive the exact schema-2 stable manifest from authenticated schema-1 RC bytes."""
    require(isinstance(candidate, dict), "Invalid RC manifest")
    require(type(candidate.get("schema")) is int and candidate["schema"] == 1
            and candidate.get("channel") == "rc", "Expected a schema-1 RC manifest")
    plan = candidate.get("version_plan")
    require(isinstance(plan, dict) and plan.get("promotion") == "promote-bytes",
            "Compact stable requires the accepted promote-bytes plan")
    assets = _assets([{key: item[key] for key in ("name", "size", "sha256")}
                      for item in candidate.get("assets", []) if isinstance(item, dict)
                      and {"name", "size", "sha256"} <= set(item)])
    expected = {item["name"]: item for item in assets}
    build = candidate.get("build_receipts")
    validation = candidate.get("validation_receipts", [])
    require(isinstance(build, list) and build, "Missing declared build receipts")
    require(isinstance(validation, list), "Invalid validation receipts")
    omit = set()
    for receipt in build + validation:
        require(isinstance(receipt, dict), "Invalid receipt declaration")
        name = receipt.get("name")
        require(_match(RECEIPT, name) and name not in omit and name in expected
                and receipt.get("sha256") == expected[name]["sha256"],
                "Receipt declaration differs from the RC inventory")
        omit.add(name)
    require({name for name in expected if _match(RECEIPT, name)} == omit, "Undeclared release-inputs asset")
    fuzz_receipts = [item for item in validation if item.get("name") == "release-inputs-fuzz.json"]
    if fuzz_receipts or "fuzzing_profile" in candidate:
        require(bool(fuzz_receipts) and "fuzz-report.json" in expected, "Incomplete declared fuzz evidence")
        require(isinstance(candidate.get("fuzzing_profile"), dict) and candidate["fuzzing_profile"],
                "Missing RC fuzz profile")
        omit.add("fuzz-report.json")
    shipped = [{key: item[key] for key in ("name", "size", "sha256")}
               for item in sorted(assets, key=lambda item: item["name"]) if item["name"] not in omit]
    value = {
        "schema": 2, "kind": KIND, "repository": candidate["repository"],
        "version": candidate["version"], "channel": "stable",
        "tag": "v" + candidate["version"], "source_sha": candidate["source_sha"],
        "assets": shipped,
        "rc_evidence": {
            "tag": candidate["tag"], "manifest_sha256": hashlib.sha256(candidate_raw).hexdigest(),
            "source_sha": candidate["source_sha"], "run_id": candidate["run_id"],
            "run_attempt": candidate["run_attempt"],
        },
    }
    return value


def verify(compact, candidate, candidate_raw):
    """Require the complete deterministic projection; never accept a bare reference."""
    require(isinstance(compact, dict) and project(candidate, candidate_raw) == compact,
            "Stable manifest differs from the authenticated RC projection")
