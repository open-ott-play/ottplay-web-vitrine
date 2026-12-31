"""Checks for staged boot-log version and revision stamping."""
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
BOOT = runpy.run_path(str(ROOT / "scripts/boot_version.py"))
stamp_document = BOOT["stamp_document"]
stage_boot_version = BOOT["stage_boot_version"]
REVISION = "abcdef0123456789abcdef0123456789abcdef01"


class BootVersionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write_tree(self, index, metadata):
        (self.root / "index.html").write_text(index, encoding="utf-8")
        if metadata is not None:
            (self.root / "build-info.json").write_text(metadata, encoding="utf-8")

    def test_new_device_line_is_followed_by_version_and_short_revision(self):
        document = (
            "            function bootPlayer() {\n"
            "                bootStatus(\"Starting...\");\n"
            "                bootLog(ott_device);\n"
            "                const next = 1;\n"
            "            }\n"
        )
        updated = stamp_document(document, "1.2.3", REVISION)
        self.assertIn(
            '                bootLog(ott_device);\n'
            '                bootLog("version: 1.2.3 revision: abcdef0");\n',
            updated,
        )
        self.assertEqual(updated.count("bootLog(ott_device);"), 1)

    def test_old_device_line_supports_crlf_and_keeps_indentation(self):
        document = '            bootLog("device: " + ott_device);\r\n            next();\r\n'
        updated = stamp_document(document, "1.2.3", REVISION)
        self.assertEqual(
            updated,
            '            bootLog("device: " + ott_device);\r\n'
            '            bootLog("version: 1.2.3 revision: abcdef0");\r\n'
            '            next();\r\n',
        )

    def test_stamping_is_idempotent_and_rejects_a_different_stamp(self):
        document = "  bootLog(ott_device);\n"
        once = stamp_document(document, "1.2.3", REVISION)
        self.assertEqual(stamp_document(once, "1.2.3", REVISION), once)
        with self.assertRaisesRegex(SystemExit, "different version stamp"):
            stamp_document('  bootLog(ott_device);\n  bootLog("version: 9.9.9 revision: 0000000");\n',
                           "1.2.3", REVISION)

    def test_missing_or_ambiguous_device_line_fails_closed(self):
        with self.assertRaisesRegex(SystemExit, "lacks the reviewed device"):
            stamp_document("bootStatus(\"Starting...\");\n", "1.2.3", REVISION)
        with self.assertRaisesRegex(SystemExit, "ambiguous"):
            stamp_document('bootLog(ott_device);\nbootLog("device: " + ott_device);\n',
                           "1.2.3", REVISION)

    def test_metadata_validation_rejects_missing_invalid_and_duplicate_fields(self):
        self.write_tree("bootLog(ott_device);\n", None)
        with self.assertRaisesRegex(SystemExit, "missing"):
            stage_boot_version(self.root)
        for metadata in (
            "{",
            '{"version": "1.2.3", "revision": "1234"}',
            '{"version": "1.2.3", "revision": "' + "A" * 40 + '"}',
            '{"version": "", "revision": "' + REVISION + '"}',
            '{"version": "1.2.3", "version": "1.2.4", "revision": "' + REVISION + '"}',
            '["1.2.3"]',
        ):
            with self.subTest(metadata=metadata):
                self.write_tree("bootLog(ott_device);\n", metadata)
                with self.assertRaises(SystemExit):
                    stage_boot_version(self.root)
        self.write_tree("bootLog(ott_device);\n",
                        json.dumps({"version": "1.2.3", "revision": REVISION}))
        self.assertEqual(stage_boot_version(self.root), ("1.2.3", "abcdef0"))
        self.assertIn('bootLog("version: 1.2.3 revision: abcdef0");',
                      (self.root / "index.html").read_text())


if __name__ == "__main__":
    unittest.main()
