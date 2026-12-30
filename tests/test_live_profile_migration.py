"""The raw-published v1.1.82 site may be repaired only at its pinned version."""
import copy
from pathlib import Path
import tempfile
import unittest

from retention_fixture import RETAIN, Reader, make_owner, make_stage, SLUG


class HostedProfileMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / "stock"
        make_stage(self.stage)
        self.original = RETAIN.snapshot(self.stage)
        self.version = RETAIN.HOSTED_PROFILE_FROM_VERSION
        self.fixture = make_owner(self.stage, version=self.version)
        self.files = self.fixture["listing"]["files"]
        self.files = [item for item in self.files
                      if not (RETAIN.protected(item["path"])
                              and item["path"] in RETAIN.HOSTED_PROFILE_MISSING)]
        for item in self.files:
            if item["path"] in RETAIN.HOSTED_PROFILE_FROM_OVERRIDES:
                item.update(RETAIN.HOSTED_PROFILE_FROM_OVERRIDES[item["path"]])
        self.fixture["listing"]["files"] = self.files
        self.output, self.receipt = self.root / "copy", self.root / "receipt.json"

    def prepare(self):
        self.reader = Reader(self.fixture)
        return RETAIN.create_copy(self.stage, self.output, self.receipt,
                                  "ottplay", SLUG, self.version, self.reader)

    def rejected(self):
        with self.assertRaises((ValueError, SystemExit)):
            self.prepare()
        self.assertFalse(self.output.exists())
        self.assertFalse(self.receipt.exists())
        self.assertEqual(RETAIN.snapshot(self.stage), self.original)

    def test_exact_live_version_restores_controls_and_reviewed_bytes(self):
        self.assertEqual(self.version, "01MAZ7ZS9ZM2PMXM26HXKJDGWW")
        self.assertEqual(RETAIN.HOSTED_PROFILE_PROXY_TO, {
            "size": 2778,
            "hash": "1cb1a047341cd52d7ef605596f619a0cf273221a1b34b4c564934ad8c5229920",
            "contentType": "application/json; charset=utf-8",
        })
        result = self.prepare()
        expected = {name: item for name, item in self.original["files"].items()
                    if RETAIN.protected(name)}
        changed = result["changedPublicationControls"]
        self.assertEqual(set(changed), RETAIN.HOSTED_PROFILE_MISSING
                         | set(RETAIN.HOSTED_PROFILE_FROM_OVERRIDES))
        for name in RETAIN.HOSTED_PROFILE_MISSING:
            self.assertEqual(changed[name], {
                "from": None,
                "to": expected[name] | {"contentType": RETAIN.protected_mime(name)},
                "reviewedFromVersion": self.version,
            })
        for name, identity in RETAIN.HOSTED_PROFILE_FROM_OVERRIDES.items():
            self.assertEqual(changed[name], {
                "from": identity,
                "to": expected[name] | {"contentType": RETAIN.protected_mime(name)},
                "reviewedFromVersion": self.version,
            })
        self.assertEqual(result["protectedFiles"], {})
        self.assertEqual(RETAIN.snapshot(self.stage), self.original)
        self.assertEqual(RETAIN.snapshot(self.output)["files"],
                         self.original["files"] | result["addedFiles"])
        self.assertFalse(any(path.startswith(("/files/demo/", "/files/msx/", "/files/.herenow/"))
                             or path == "/files/local/swop.json"
                             for path, _ in self.reader.calls))

    def test_other_version_cannot_reuse_migration(self):
        self.version = "different-version-with-the-same-live-profile"
        self.fixture["metadata"]["currentVersionId"] = self.version
        self.fixture["listing"]["currentVersionId"] = self.version
        self.rejected()
        self.assertEqual(len(self.reader.calls), 2)

    def test_each_live_override_identity_is_required(self):
        baseline = copy.deepcopy(self.fixture)
        for name in sorted(RETAIN.HOSTED_PROFILE_FROM_OVERRIDES):
            for key, value in (("hash", "0" * 64), ("size", 1), ("contentType", "text/html")):
                with self.subTest(path=name, key=key):
                    self.fixture = copy.deepcopy(baseline)
                    entry = next(item for item in self.fixture["listing"]["files"]
                                 if item["path"] == name)
                    entry[key] = value
                    self.rejected()
                    self.assertEqual(len(self.reader.calls), 2)

    def test_partial_extra_or_unrelated_owner_changes_are_rejected(self):
        baseline = copy.deepcopy(self.fixture)
        for mutation in ("missing", "extra", "old_proxy", "unrelated"):
            with self.subTest(mutation=mutation):
                self.fixture = copy.deepcopy(baseline)
                files = self.fixture["listing"]["files"]
                if mutation == "missing":
                    files.remove(next(item for item in files if item["path"] == "demo/pattern0.ts"))
                elif mutation == "extra":
                    files.append({"path": ".herenow/extra.json", "size": 2,
                                  "hash": RETAIN.sha256(b"{}"),
                                  "contentType": "application/json; charset=utf-8"})
                elif mutation == "old_proxy":
                    files.append({"path": ".herenow/proxy.json", "size": 2509,
                                  "hash": "1db5fd88531bf0e6844c99ba5dd4fcd8f2b6b843c408ff5d6c4e6a45571ca625",
                                  "contentType": "application/json; charset=utf-8"})
                else:
                    next(item for item in files if item["path"] == "demo/pattern0.ts")["hash"] = "0" * 64
                self.rejected()
                self.assertEqual(len(self.reader.calls), 2)

    def test_changed_stock_destination_cannot_use_migration(self):
        stock = copy.deepcopy(self.original)
        stock["files"][RETAIN.EPG_PROXY_PATH]["hash"] = "0" * 64
        owner = {item["path"]: {key: item[key] for key in ("size", "hash", "contentType")}
                 for item in self.fixture["listing"]["files"]}
        reader = Reader(self.fixture)
        with self.assertRaisesRegex(ValueError, "publication controls"):
            RETAIN.check_protected(stock, owner, self.version, reader)
        self.assertEqual(reader.calls, [])

    def test_already_repaired_owner_uses_normal_preservation_at_any_version(self):
        self.version = "later-accepted-version"
        self.fixture = make_owner(self.stage, version=self.version)
        result = self.prepare()
        self.assertEqual(result["changedPublicationControls"], {})
        self.assertEqual(len(result["protectedFiles"]), 19)


if __name__ == "__main__":
    unittest.main()
