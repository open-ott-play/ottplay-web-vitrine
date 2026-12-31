#!/usr/bin/env python3
"""Safely restore a reviewed here.now version and verify the hosted proxy manifest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import sys
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROXY_PATH = ROOT / "static/.herenow/proxy.json"
PROXY_SUFFIX = "/files/.herenow/proxy.json"
HTTP_TIMEOUT_SECONDS = 30
MAX_JSON_BYTES = 4_000_000
MAX_PROXY_BYTES = 1_000_000
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CLIENT_NAME = "ottplay-web-vitrine/rollback-herenow"


class RollbackError(ValueError):
    """A safe diagnostic without response bodies or credentials."""


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_handler():
    context = ssl.create_default_context()
    context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
    level = os.environ.get("OTTPLAY_TLS_SECURITY_LEVEL")
    if level is not None:
        if level not in ("2", "3", "4", "5"):
            raise RollbackError("OTTPLAY_TLS_SECURITY_LEVEL must be 2, 3, 4 or 5")
        if int(level) > context.security_level:
            ciphers = ":".join(cipher["name"] for cipher in context.get_ciphers()
                               if cipher["protocol"] != "TLSv1.3")
            context.set_ciphers(ciphers + ":@SECLEVEL=" + level)
    return request.HTTPSHandler(context=context)


def require(condition, message):
    if not condition:
        raise RollbackError(message)


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, "here.now response contains duplicate JSON keys")
        result[name] = value
    return result


def reject_constant(_value):
    raise RollbackError("here.now response contains an invalid JSON constant")


def decode_json(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                           parse_constant=reject_constant)
    except RollbackError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise RollbackError("here.now response is not valid JSON") from None
    return value


def load_credentials():
    key = os.environ.get("HERENOW_API_KEY", "").strip()
    if not key:
        path = Path.home() / ".herenow/credentials"
        try:
            key = "".join(path.read_text(encoding="utf-8").split())
        except (OSError, UnicodeError):
            raise RollbackError("Set HERENOW_API_KEY or write ~/.herenow/credentials") from None
    require(isinstance(key, str) and key
            and not any(ord(char) < 33 or ord(char) > 126 for char in key),
            "Missing or invalid here.now credentials")
    return key


def reviewed_proxy_hash(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(),
            "Reviewed proxy manifest is missing or is not a regular file")
    require(path.stat().st_size <= MAX_PROXY_BYTES,
            "Reviewed proxy manifest exceeds its size bound")
    raw = path.read_bytes()  # NOSONAR(S8707) operator-supplied reviewed manifest checked as a regular file
    require(0 < len(raw) <= MAX_PROXY_BYTES, "Reviewed proxy manifest is empty or too large")
    return hashlib.sha256(raw).hexdigest(), len(raw)


class OwnerClient:
    """Owner API client that never forwards credentials to a redirect or other host."""

    def __init__(self, workspace, slug, key, opener=None):
        require(isinstance(workspace, str) and TOKEN.fullmatch(workspace),
                "Invalid here.now workspace")
        require(isinstance(slug, str) and TOKEN.fullmatch(slug), "Invalid here.now slug")
        require(isinstance(key, str) and key
                and not any(ord(char) < 33 or ord(char) > 126 for char in key),
                "Missing or invalid here.now credentials")
        self.slug = slug
        self.base = "https://here.now/api/v1/publish/" + slug
        self.headers = {
            "Authorization": "Bearer " + key,
            "X-HereNow-Account": workspace,
            "X-HereNow-Client": CLIENT_NAME,
            "Accept": "application/json",
        }
        self.opener = opener or request.build_opener(NoRedirect(), https_handler())

    def _request(self, method, suffix, *, data=None, limit=MAX_JSON_BYTES):
        url = self.base + suffix
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
                require(response.status == 200 and response.geturl() == req.full_url,
                        "here.now request failed or was redirected")
                raw = response.read(limit + 1)
                version_header = response.headers.get("X-HereNow-Version")
        except RollbackError:
            raise
        except error.HTTPError as exc:
            code = exc.code
            exc.close()
            require(False, f"here.now request failed with HTTP {code}")
        except (error.URLError, OSError, ValueError):
            raise RollbackError("here.now request failed or was redirected") from None
        require(len(raw) <= limit, "here.now response exceeds its size bound")
        return raw, version_header

    def metadata(self):
        raw, _version = self._request("GET", "")
        return decode_json(raw)

    def versions(self):
        raw, _version = self._request("GET", "/versions")
        return decode_json(raw)

    def restore(self, version):
        require(isinstance(version, str) and TOKEN.fullmatch(version),
                "Invalid here.now version identifier")
        raw, _version = self._request(
            "POST", "/versions/" + version + "/restore")
        return decode_json(raw)

    def proxy(self):
        raw, version_header = self._request(
            "GET", PROXY_SUFFIX, limit=MAX_PROXY_BYTES)
        return raw, version_header


def validate_metadata(metadata, slug, expected_version):
    require(isinstance(metadata, dict), "here.now metadata is not an object")
    require(metadata.get("slug") == slug, "here.now metadata names a different site")
    require(metadata.get("currentVersionId") == expected_version,
            "here.now current version changed; review live metadata again")
    require("pendingVersionId" in metadata and metadata["pendingVersionId"] is None,
            "here.now has a pending publication; wait for it to finish or resolve it")


def validate_target(versions, slug, expected_version, target_version):
    require(isinstance(versions, dict), "here.now version history is not an object")
    require(versions.get("slug") == slug, "here.now version history names a different site")
    if "currentVersionId" in versions:
        require(versions["currentVersionId"] == expected_version,
                "here.now current version changed during preflight")
    entries = versions.get("versions")
    require(isinstance(entries, list) and entries and len(entries) <= 1000,
            "here.now version history is missing or too large")
    seen = set()
    target = None
    for entry in entries:
        require(isinstance(entry, dict), "here.now version entry is invalid")
        version_id = entry.get("versionId")
        require(isinstance(version_id, str) and TOKEN.fullmatch(version_id),
                "here.now version entry has an invalid identifier")
        require(version_id not in seen, "here.now version history contains duplicate versions")
        seen.add(version_id)
        require(isinstance(entry.get("source"), str) and entry["source"],
                "here.now version entry has an invalid source")
        if "createdAt" in entry:
            require(isinstance(entry["createdAt"], str), "here.now version entry has an invalid timestamp")
        restored = entry.get("restoredFromVersionId")
        if restored is not None:
            require(isinstance(restored, str) and TOKEN.fullmatch(restored),
                    "here.now version entry has an invalid restore origin")
        if version_id == target_version:
            target = entry
    require(target is not None, "Target version is not in retained here.now history")
    require(target.get("restoredFromVersionId") is None,
            "Target version is a restore event and cannot be restored")
    require(target.get("current") is not True, "Target version is already the current version")
    return target


def restore_and_check(client, slug, version):
    result = client.restore(version)
    require(isinstance(result, dict), "here.now restore response is not an object")
    require(result.get("success") is True, "here.now restore was not successful")
    require(result.get("slug") == slug, "here.now restore response names a different site")
    require(result.get("currentVersionId") == version,
            "here.now restore response did not report the target as current")
    require(isinstance(result.get("siteUrl"), str) and result["siteUrl"],
            "here.now restore response lacks a site URL")
    return result


def run_rollback(slug, workspace, expected_version, target_version, *,
                 apply, proxy_path=DEFAULT_PROXY_PATH, key=None, opener=None):
    require(isinstance(workspace, str) and TOKEN.fullmatch(workspace),
            "Invalid here.now workspace")
    require(isinstance(slug, str) and TOKEN.fullmatch(slug), "Invalid here.now slug")
    require(isinstance(expected_version, str) and TOKEN.fullmatch(expected_version),
            "Invalid expected here.now version")
    require(isinstance(target_version, str) and TOKEN.fullmatch(target_version),
            "Invalid target here.now version")
    require(expected_version != target_version,
            "Target version must differ from the expected current version")
    proxy_hash, proxy_bytes = reviewed_proxy_hash(proxy_path)
    client = OwnerClient(workspace, slug, key or load_credentials(), opener=opener)

    metadata = client.metadata()
    validate_metadata(metadata, slug, expected_version)
    target = validate_target(client.versions(), slug, expected_version, target_version)

    result = {
        "slug": slug,
        "workspace": workspace,
        "currentVersionId": expected_version,
        "targetVersionId": target_version,
        "targetSource": target["source"],
        "proxySha256": proxy_hash,
        "proxyBytes": proxy_bytes,
        "applied": False,
    }
    if "createdAt" in target:
        result["targetCreatedAt"] = target["createdAt"]
    if not apply:
        return result

    restore_and_check(client, slug, target_version)
    raw, live_version = client.proxy()
    live_hash = hashlib.sha256(raw).hexdigest()
    if live_hash != proxy_hash or (live_version is not None and live_version != target_version):
        try:
            restore_and_check(client, slug, expected_version)
        except RollbackError:
            raise RollbackError(
                "Proxy verification failed after restoring " + target_version
                + "; automatic restore of " + expected_version + " failed") from None
        raise RollbackError(
            "Proxy verification failed after restoring " + target_version
            + "; original version " + expected_version + " restored automatically")

    result["applied"] = True
    result["verifiedProxySha256"] = live_hash
    return result


def main(argv=None, opener=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace", default="ottplay", help="here.now workspace/account")
    parser.add_argument("--slug", required=True, help="here.now site slug")
    parser.add_argument("--expected-version", required=True,
                        help="reviewed current version from live owner metadata")
    parser.add_argument("--target-version", required=True,
                        help="earlier non-restore version to restore")
    parser.add_argument("--proxy", type=Path, default=DEFAULT_PROXY_PATH,
                        help="reviewed proxy manifest to verify after restore")
    parser.add_argument("--apply", action="store_true",
                        help="perform the restore; without this flag only preflight reads run")
    args = parser.parse_args(argv)
    try:
        key = load_credentials()
        result = run_rollback(
            args.slug, args.workspace, args.expected_version, args.target_version,
            apply=args.apply, proxy_path=args.proxy, key=key, opener=opener)
    except RollbackError as error:
        print("error: " + str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
