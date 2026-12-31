"""Stamp the release version and short revision into the staged boot log."""
import json
from pathlib import Path
import re
import sys

from stage_files import regular_file as _regular_file

INDEX_PATH = Path("index.html")
BUILD_INFO_PATH = Path("build-info.json")
MAX_METADATA_BYTES = 2_000_000
VERSION_PATTERN = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")
REVISION_PATTERN = re.compile(r"[0-9a-f]{40}")
DEVICE_LOGS = (
    re.compile(r'^(?P<indent>[ \t]*)bootLog\("device: "\s*\+\s*ott_device\);[ \t]*(?P<eol>\r?\n|$)', re.MULTILINE),
    re.compile(r"^(?P<indent>[ \t]*)bootLog\(ott_device\);[ \t]*(?P<eol>\r?\n|$)", re.MULTILINE),
)
STAMP_PREFIX = 'bootLog("version: '


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON key")
        result[name] = value
    return result


def read_metadata(directory):
    path = _regular_file(directory, BUILD_INFO_PATH, "Player build metadata")
    if path.stat().st_size > MAX_METADATA_BYTES:
        raise SystemExit("Player build metadata is too large")
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    except (UnicodeError, ValueError):
        raise SystemExit("Player build metadata must contain valid JSON without duplicate keys") from None
    if not isinstance(metadata, dict):
        raise SystemExit("Player build metadata must be a JSON object")
    version, revision = metadata.get("version"), metadata.get("revision")
    if not isinstance(version, str) or VERSION_PATTERN.fullmatch(version) is None:
        raise SystemExit("Player build metadata has an invalid version")
    if not isinstance(revision, str) or REVISION_PATTERN.fullmatch(revision) is None:
        raise SystemExit("Player build metadata has an invalid revision")
    return version, revision


def stamp_document(document, version, revision):
    line = f'{STAMP_PREFIX}{version} revision: {revision[:7]}");'
    matches = [match for pattern in DEVICE_LOGS for match in pattern.finditer(document)]
    if not matches:
        raise SystemExit("Player bootstrap lacks the reviewed device boot log line")
    if len(matches) != 1:
        raise SystemExit("Player bootstrap has ambiguous device boot log lines")
    if STAMP_PREFIX in document:
        if document.count(line) == 1:
            return document
        raise SystemExit("Player bootstrap already carries a different version stamp")
    match = matches[0]
    indent = match.group("indent")
    eol = match.group("eol")
    insertion = (eol or "\n") + indent + line
    if eol:
        position = match.end()
        insertion = indent + line + eol
    else:
        position = match.end()
    return document[:position] + insertion + document[position:]


def stage_boot_version(directory):
    version, revision = read_metadata(directory)
    index = _regular_file(directory, INDEX_PATH, "Player bootstrap")
    document = index.read_text(encoding="utf-8")  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    updated = stamp_document(document, version, revision)
    if updated != document:
        index.write_text(updated, encoding="utf-8")  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    return version, revision[:7]


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: boot_version.py <staged-directory>")
    version, short = stage_boot_version(Path(sys.argv[1]))
    print(f"Player boot version {version} ({short}) stage verified")
