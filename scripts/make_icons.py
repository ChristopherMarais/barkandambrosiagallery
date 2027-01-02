#!/usr/bin/env python3
"""Make the site's own small icon font: only the icons that the site uses ("fi-rr-*", in Flaticon's regular rounded style).

Writes beetlesgallery/static/fonts/uicons/uicons-regular-rounded.woff2 (and LICENSE.txt beside it) and
beetlesgallery/static/css/icons.css. Run it after using an icon that the site did not use before. It needs fonttools
and brotli, which the site itself does not, so run it in a throwaway container, from the repository's folder:

    docker run --rm -v "$PWD:/src" -w /src python:3.11-slim sh -c \
        "pip install -q fonttools==4.69.1 brotli==1.2.0 && python scripts/make_icons.py"

Both sources are npm packages that may be copied, pinned by their SHA-256: Flaticon's UIcons 2.2.0 (MIT) and, for the
few icons it does not have, lucide-static 1.98.0 (ISC; some of it from Feather, MIT). Do not take the font that
Flaticon's CDN serves, nor a later version of their package: neither may be copied into a public repository. With
--package <folder> the two packages are read from that folder instead, under the names in SOURCES.
"""
import argparse
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "beetlesgallery"
FONT = SITE / "static" / "fonts" / "uicons" / "uicons-regular-rounded.woff2"
CSS = SITE / "static" / "css" / "icons.css"

SOURCES = {  # file name: (address, SHA-256)
    "flaticon-uicons-2.2.0.tgz": (
        "https://registry.npmjs.org/@flaticon/flaticon-uicons/-/flaticon-uicons-2.2.0.tgz",
        "a49fc86358a8245cc2b03a208c2c0b5fa30c06a2471cea1181fccf6c9cc515c6"),
    "lucide-static-1.98.0.tgz": (
        "https://registry.npmjs.org/lucide-static/-/lucide-static-1.98.0.tgz",
        "1a9a1321e3653a2638814ca49aaa6923479e37f2f39aa02c7515b06e63d9ad26"),
}

# The icons that come from Lucide: our class name (it stays "fi-rr-...", so that the one CSS rule and all code go on
# working) and Lucide's name for the picture.
LUCIDE = {
    "fi-rr-compass": "compass",
    "fi-rr-medal": "medal",
    "fi-rr-pickaxe": "pickaxe",
    "fi-rr-rabbit": "rabbit",
    "fi-rr-worm": "worm",
}
LUCIDE_FIRST_CODE = 0xFA00   # their places in our font: Flaticon 2.2.0 ends at U+F9F0
LUCIDE_GROW = 24 / 22        # Lucide leaves 1 of its 24 units free on each side, Flaticon's icons fill the whole square

# Names that code puts together from a beginning and an end: each beginning with all its ends.
PUT_TOGETHER = {"fi-rr-angle-small-": ("down", "right")}
# The package's own rule for every icon, as it is
BASE_RULE = """i[class^="fi-rr-"]:before, i[class*=" fi-rr-"]:before, span[class^="fi-rr-"]:before, span[class*="fi-rr-"]:before {
  font-family: uicons-regular-rounded !important;
  font-style: normal;
  font-weight: normal !important;
  font-variant: normal;
  text-transform: none;
  line-height: 1;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}
"""
# Ours: while the font is on its way (invisible, font-display: block) an icon already has its size, so nothing moves when
# it arrives. Every icon is 1em square (wider only by the letter spacing of its label) with its baseline at the bottom; "contain: layout" takes the baseline from the box
# rather than from whichever font stands in.
SIZE_RULE = """i[class^="fi-rr-"]:before, i[class*=" fi-rr-"]:before, span[class^="fi-rr-"]:before, span[class*="fi-rr-"]:before {
  display: inline-block;
  min-width: 1em;
  height: 1em;
  contain: layout;
}
"""

NAME = re.compile(r"fi-rr-[a-z0-9]+(?:-[a-z0-9]+)*")
BEGINNING = re.compile(r"""fi-rr-(?:[a-z0-9]+-)*(?=\$\{|\{|['"`]\s*\+)""")


def site_files():
    """The templates, the site's own scripts and stylesheets and the Python files; no tests, no other people's code."""
    for path in sorted(SITE.rglob("*")):
        name = path.name
        if path.suffix not in (".html", ".js", ".py", ".css") or name in ("style.css", "icons.css"):
            continue
        if name.startswith("test_") or name.endswith(".min.js") or "vendor" in path.parts:
            continue
        yield path


def used_names():
    """Every icon name the site uses. Stops when code puts together a name that PUT_TOGETHER does not know."""
    names = set()
    for path in site_files():
        text = path.read_text(encoding="utf-8")
        # the beginnings of put-together names come out first: "fi-rr-angle" alone is no name of theirs
        names.update(NAME.findall(BEGINNING.sub("", text)))
        for beginning in BEGINNING.findall(text):
            if beginning not in PUT_TOGETHER:
                sys.exit(f"{path.relative_to(ROOT)} puts an icon name together from '{beginning}': add its ends to "
                         "PUT_TOGETHER in scripts/make_icons.py, or write the full names.")
            names.update(beginning + end for end in PUT_TOGETHER[beginning])
    return names


def source(name, folder):
    url, sha256 = SOURCES[name]
    if folder:
        data = (Path(folder) / name).read_bytes()
    else:
        request = urllib.request.Request(url, headers={"User-Agent": "make-icons"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            data = answer.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"{name} is not the file this script was written for (wrong SHA-256): {url}")
    return data


def member(package, name):
    with tarfile.open(fileobj=io.BytesIO(package)) as archive:
        return archive.extractfile(f"package/{name}").read()


def add_lucide(font, package, names):
    """Copy the outlines of these icons from Lucide's font into ours, each at a code point of its own. Returns those."""
    from fontTools.pens.transformPen import TransformPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont

    codes = json.loads(member(package, "font/codepoints.json"))
    lucide = TTFont(io.BytesIO(member(package, "font/lucide.woff2")))
    pictures, picture_names = lucide.getGlyphSet(), lucide.getBestCmap()
    em, theirs = font["head"].unitsPerEm, lucide["head"].unitsPerEm
    # both fonts draw their square from the baseline up: grow the picture around its middle, then fit it into our em
    scale = em / theirs * LUCIDE_GROW
    shift = em / 2 - theirs / 2 * scale
    glyf, places = font["glyf"], {}
    for code, name in enumerate(names, LUCIDE_FIRST_CODE):
        pen = TTGlyphPen(None)
        pictures[picture_names[codes[LUCIDE[name]]]].draw(TransformPen(pen, (scale, 0, 0, scale, shift, shift)))
        glyph = pen.glyph()
        own = "lucide-" + LUCIDE[name]
        order = font.getGlyphOrder() + [own]
        font.setGlyphOrder(order)
        glyf.glyphOrder = order
        glyf.glyphs[own] = glyph
        # the font keeps its stored boxes (see main), so the new glyph's box and side bearing are set here
        glyph.recalcBounds(glyf)
        font["hmtx"][own] = (em, glyph.xMin)
        font["maxp"].maxPoints = max(font["maxp"].maxPoints, len(glyph.coordinates))
        font["maxp"].maxContours = max(font["maxp"].maxContours, glyph.numberOfContours)
        for table in font["cmap"].tables:
            if table.isUnicode():
                table.cmap[code] = own
        places[name] = f"{code:x}"
    font["maxp"].numGlyphs = len(font.getGlyphOrder())
    return places


def main():
    from fontTools.subset import Options, Subsetter
    from fontTools.ttLib import TTFont

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--package", help="a folder with the files of SOURCES, instead of downloading them")
    folder = parser.parse_args().package

    flaticon = source("flaticon-uicons-2.2.0.tgz", folder)
    lucide = source("lucide-static-1.98.0.tgz", folder)
    full_css = member(flaticon, "css/regular/rounded.css").decode("utf-8")
    codes = dict(re.findall(r'\.(fi-rr-[a-z0-9-]+):before\s*\{\s*content:\s*"\\([0-9a-f]+)"', full_css))
    names = sorted(used_names())
    from_lucide = [name for name in names if name in LUCIDE]
    from_flaticon = [name for name in names if name not in LUCIDE]
    unknown = [name for name in from_flaticon if name not in codes]
    if unknown:
        sys.exit(f"These icons do not exist in the font: {', '.join(unknown)}. Use other names, or add them to LUCIDE.")

    # recalcTimestamp=False keeps the font's own dates, so that a second run writes the same bytes. recalcBBoxes=False
    # keeps the glyphs' boxes as they are: Flaticon's do not match the outlines, and a browser moves an icon sideways
    # when they are worked out anew.
    full_font = member(flaticon, "css/uicons-regular-rounded-GCYF47FY.woff2")
    font = TTFont(io.BytesIO(full_font), recalcTimestamp=False, recalcBBoxes=False)
    subsetter = Subsetter(Options())
    subsetter.populate(unicodes=[int(codes[name], 16) for name in from_flaticon])
    subsetter.subset(font)
    codes.update(add_lucide(font, lucide, from_lucide))
    font.flavor = "woff2"
    FONT.parent.mkdir(parents=True, exist_ok=True)
    font.save(FONT)

    texts = [
        ("Flaticon UIcons 2.2.0, regular rounded (npm @flaticon/flaticon-uicons): all icons but those below.",
         member(flaticon, "LICENSE")),
        (f"Lucide 1.98.0 (npm lucide-static): {', '.join(LUCIDE[name] for name in from_lucide)}.",
         member(lucide, "LICENSE")),
    ]
    licence = "".join(f"{what}\n\n{text.decode('utf-8').strip()}\n\n\n" for what, text in texts)
    (FONT.parent / "LICENSE.txt").write_text(licence.replace("\r\n", "\n").rstrip() + "\n", encoding="utf-8",
                                             newline="\n")

    css = ("/* Made by scripts/make_icons.py: do not edit by hand. Flaticon UIcons 2.2.0 and a few icons of Lucide,\n"
           "   only those the site uses.\n"
           "   Licence: ../fonts/uicons/LICENSE.txt */\n"
           "@font-face {\n"
           '  font-family: "uicons-regular-rounded";\n'
           '  src: url("../fonts/uicons/uicons-regular-rounded.woff2") format("woff2");\n'
           "  font-display: block;\n"
           "}\n" + BASE_RULE + SIZE_RULE)
    css += "".join(f'.{name}:before {{ content: "\\{codes[name]}"; }}\n' for name in names)
    CSS.write_text(css, encoding="utf-8", newline="\n")
    print(f"{len(names)} icons, font {FONT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
