"""Checks for staged WOFF2 fonts with TTF fallback."""
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
FONTS = runpy.run_path(str(ROOT / "scripts/font_compat.py"))
rewrite_stylesheet = FONTS["rewrite_stylesheet"]
stage_fonts = FONTS["stage_fonts"]

CONVERTED_CSS = (
    '@font-face {\n'
    '    font-family: "Roboto";\n'
    '    src: url(../fonts/Roboto-Regular.woff2) format("woff2"),\n'
    '        url(../fonts/Roboto-Regular.ttf) format("truetype");\n'
    '}\n'
)


def make_font_tree(root, css):
    (root / "styles").mkdir(parents=True)
    (root / "fonts").mkdir()
    (root / "styles" / "player.css").write_text(css, encoding="utf-8")
    (root / "fonts" / "Roboto-Regular.ttf").write_bytes(b"ttf-fixture")


class FontCompatTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_rewrite_adds_woff2_before_ttf_and_leaves_multisource_rules(self):
        css = (
            "@font-face {\n"
            '    font-family: "Roboto";\n'
            '    src: url(../fonts/Roboto-Regular.ttf);\n'
            "}\n"
            "@font-face {\n"
            '    font-family: "fontello";\n'
            '    src: url("../fonts/fontello.eot?1");\n'
            "    src:\n"
            '        url("../fonts/fontello.woff2?1") format("woff2"),\n'
            '        url("../fonts/fontello.ttf?1") format("truetype");\n'
            "}\n"
        )
        updated, names = rewrite_stylesheet(css)
        self.assertEqual(names, ["Roboto-Regular"])
        self.assertIn(
            'src: url(../fonts/Roboto-Regular.woff2) format("woff2"),\n'
            '        url(../fonts/Roboto-Regular.ttf) format("truetype");',
            updated,
        )
        self.assertEqual(updated.count("fontello.ttf?1"), 1)
        self.assertEqual(updated.count("fontello.woff2?1"), 1)
        self.assertEqual(rewrite_stylesheet(updated), (updated, []))

    def test_already_converted_fonts_are_a_noop_without_a_converter(self):
        make_font_tree(self.root, CONVERTED_CSS)
        (self.root / "fonts" / "Roboto-Regular.woff2").write_bytes(b"wOF2fixture")

        def reject_conversion(source, target):
            raise AssertionError("no conversion is needed")

        before_css = (self.root / "styles" / "player.css").read_bytes()
        before_woff2 = (self.root / "fonts" / "Roboto-Regular.woff2").read_bytes()
        self.assertEqual(stage_fonts(self.root, converter=reject_conversion), [])
        self.assertEqual((self.root / "styles" / "player.css").read_bytes(), before_css)
        self.assertEqual((self.root / "fonts" / "Roboto-Regular.woff2").read_bytes(), before_woff2)
        self.assertEqual((self.root / "fonts" / "Roboto-Regular.ttf").read_bytes(), b"ttf-fixture")

    def test_missing_woff2_is_converted_and_css_keeps_ttf_fallback(self):
        css = '@font-face {\n    font-family: "Roboto";\n    src: url(../fonts/Roboto-Regular.ttf);\n}\n'
        make_font_tree(self.root, css)
        calls = []

        def convert(source, target):
            calls.append(source.name)
            target.write_bytes(b"wOF2converted")

        self.assertEqual(stage_fonts(self.root, converter=convert), ["Roboto-Regular"])
        self.assertEqual(calls, ["Roboto-Regular.ttf"])
        self.assertEqual((self.root / "fonts" / "Roboto-Regular.woff2").read_bytes(), b"wOF2converted")
        self.assertEqual((self.root / "fonts" / "Roboto-Regular.ttf").read_bytes(), b"ttf-fixture")
        self.assertEqual((self.root / "styles" / "player.css").read_text(), CONVERTED_CSS)
        self.assertEqual(list((self.root / "fonts").glob("*.tmp")), [])

    def test_missing_ttf_or_invalid_existing_woff2_is_rejected(self):
        css = '@font-face {\n    font-family: "Roboto";\n    src: url(../fonts/Roboto-Regular.ttf);\n}\n'
        make_font_tree(self.root, css)
        (self.root / "fonts" / "Roboto-Regular.ttf").unlink()
        with self.assertRaisesRegex(SystemExit, "missing"):
            stage_fonts(self.root, converter=lambda source, target: None)

        make_font_tree(self.root / "other", CONVERTED_CSS)
        (self.root / "other" / "fonts" / "Roboto-Regular.woff2").write_bytes(b"not-woff2")
        with self.assertRaisesRegex(SystemExit, "invalid header"):
            stage_fonts(self.root / "other")

    def test_real_fonttools_conversion_when_available(self):
        try:
            import brotli  # noqa: F401
            from fontTools.fontBuilder import FontBuilder
            from fontTools.pens.ttGlyphPen import TTGlyphPen
            from fontTools.ttLib import TTFont
        except ImportError:
            self.skipTest("fonttools and brotli are not installed")
        make_font_tree(
            self.root,
            '@font-face {\n    font-family: "Roboto";\n    src: url(../fonts/Roboto-Regular.ttf);\n}\n',
        )
        builder = FontBuilder(1000, isTTF=True)
        builder.setupGlyphOrder([".notdef", "A"])
        builder.setupCharacterMap({0x41: "A"})
        empty = TTGlyphPen(None)
        letter = TTGlyphPen(None)
        letter.moveTo((0, 0))
        letter.lineTo((0, 700))
        letter.lineTo((500, 700))
        letter.lineTo((500, 0))
        letter.closePath()
        builder.setupGlyf({".notdef": empty.glyph(), "A": letter.glyph()})
        builder.setupHorizontalMetrics({".notdef": (500, 0), "A": (500, 0)})
        builder.setupHorizontalHeader(ascent=800, descent=-200)
        builder.setupNameTable({"familyName": "Test", "styleName": "Regular"})
        builder.setupOS2()
        builder.setupPost()
        builder.save(str(self.root / "fonts" / "Roboto-Regular.ttf"))
        self.assertEqual(stage_fonts(self.root), ["Roboto-Regular"])
        output = TTFont(self.root / "fonts" / "Roboto-Regular.woff2")
        self.assertEqual(output.flavor, "woff2")
        self.assertEqual(output.getBestCmap(), {0x41: "A"})
        self.assertTrue((self.root / "fonts" / "Roboto-Regular.ttf").is_file())
