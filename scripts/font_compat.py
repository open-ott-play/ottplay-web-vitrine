"""Convert referenced TTF player fonts to WOFF2 during staging, keeping TTF fallbacks."""
import os
from pathlib import Path
import re
import sys
import tempfile

from stage_files import regular_file as _regular_file

STYLESHEET_PATH = Path("styles/player.css")
FONT_DIR = Path("fonts")
FONT_FACE = re.compile(r"@font-face\s*\{[^}]*\}", re.DOTALL)
SRC_DECLARATION = re.compile(r"\bsrc\s*:")
SINGLE_TTF_SRC = re.compile(
    r'(?P<lead>src\s*:\s*)url\(\s*(?P<quote>["\']?)(?P<path>\.\./fonts/(?P<name>[A-Za-z0-9][A-Za-z0-9_.-]*)\.ttf)(?P=quote)\s*\)\s*;'
)
FONT_URL = re.compile(r'url\(\s*["\']?\.\./fonts/(?P<name>[A-Za-z0-9][A-Za-z0-9_.-]*)\.(?P<kind>ttf|woff2)["\']?\s*\)')
WOFF2_SIGNATURE = b"wOF2"


def _rewrite_face(match):
    block = match.group(0)
    if len(SRC_DECLARATION.findall(block)) != 1:
        return block
    source = SINGLE_TTF_SRC.search(block)
    if source is None:
        return block
    name = source.group("name")
    replacement = (
        f'{source.group("lead")}url(../fonts/{name}.woff2) format("woff2"),\n'
        f'        url(../fonts/{name}.ttf) format("truetype");'
    )
    return block[:source.start()] + replacement + block[source.end():]


def rewrite_stylesheet(text):
    """Rewrite single-TTF @font-face rules to WOFF2 first with a TTF fallback."""
    names = []

    def replace(match):
        updated = _rewrite_face(match)
        if updated != match.group(0):
            source = SINGLE_TTF_SRC.search(match.group(0))
            if source.group("name") not in names:
                names.append(source.group("name"))
        return updated

    return FONT_FACE.sub(replace, text), names


def convert_ttf(source, target):
    try:
        import brotli  # noqa: F401
        from fontTools.ttLib import TTFont
    except ImportError:
        raise SystemExit("Font WOFF2 conversion requires fonttools and brotli") from None
    font = TTFont(source)
    try:
        font.flavor = "woff2"
        font.save(target)
    finally:
        font.close()


def _ensure_woff2(directory, name, source, converter):
    target = Path(directory) / FONT_DIR / f"{name}.woff2"
    if target.is_symlink():
        raise SystemExit("Player WOFF2 font must not be a symlink")
    if target.exists():
        raw = _regular_file(directory, FONT_DIR / f"{name}.woff2", "Player WOFF2 font").read_bytes()  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
        if len(raw) < 4 or raw[:4] != WOFF2_SIGNATURE:
            raise SystemExit("Player WOFF2 font has an invalid header")
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{name}.", suffix=".woff2.tmp", dir=target.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
        converter(source, temporary)
        raw = temporary.read_bytes()
        if len(raw) < 4 or raw[:4] != WOFF2_SIGNATURE:
            raise SystemExit("Converted player font is not a WOFF2 file")
        os.replace(temporary, target)  # NOSONAR(S8707) temporary created in verified stage font directory
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def verify_fonts(directory):
    """Require every staged TTF face to prefer an existing WOFF2 font and keep TTF."""
    stylesheet = _regular_file(directory, STYLESHEET_PATH, "Player stylesheet")
    text = stylesheet.read_text(encoding="utf-8")  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    rewritten, remaining = rewrite_stylesheet(text)
    if remaining or rewritten != text:
        raise SystemExit("Player stylesheet still contains unconverted TTF-only @font-face rules")
    for block in FONT_FACE.findall(text):
        fonts = {}
        for match in FONT_URL.finditer(block):
            fonts.setdefault(match.group("name"), set()).add(match.group("kind"))
        for name, kinds in fonts.items():
            if "ttf" in kinds and "woff2" not in kinds:
                raise SystemExit(f"Player font {name} lacks a WOFF2 source before its TTF fallback")
            for kind in kinds:
                relative = FONT_DIR / f"{name}.{kind}"
                path = _regular_file(directory, relative, f"Player {kind.upper()} font")
                raw = path.read_bytes()  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
                if not raw:
                    raise SystemExit(f"Player {kind.upper()} font must not be empty: {name}")
                if kind == "woff2" and raw[:4] != WOFF2_SIGNATURE:
                    raise SystemExit(f"Player WOFF2 font has an invalid header: {name}")


def stage_fonts(directory, converter=None):
    """Convert referenced TTF fonts to WOFF2 and update the player stylesheet."""
    stylesheet = _regular_file(directory, STYLESHEET_PATH, "Player stylesheet")
    text = stylesheet.read_text(encoding="utf-8")  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    updated, names = rewrite_stylesheet(text)
    convert = converter or convert_ttf
    for name in names:
        source = _regular_file(directory, FONT_DIR / f"{name}.ttf", "Player TTF font")
        if source.stat().st_size == 0:
            raise SystemExit(f"Player TTF font must not be empty: {name}")
        _ensure_woff2(directory, name, source, convert)
    if updated != text:
        stylesheet.write_text(updated, encoding="utf-8")  # NOSONAR(S8707) operator-supplied prepared stage verified by regular_file
    verify_fonts(directory)
    return names


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: font_compat.py <staged-directory>")
    converted = stage_fonts(Path(sys.argv[1]))
    print("Player fonts staged" + (": " + ", ".join(converted) if converted else " (already WOFF2)"))
