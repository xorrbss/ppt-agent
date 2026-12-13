"""Local font discovery and baseline-relative FreeType measurements for SVG text."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import file_digest, sha256
from io import BytesIO
import struct
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

from fontTools.ttLib import TTFont, TTLibError
from PIL import ImageFont

from services.svg_templates.frame_fonts import (
    MAX_FONT_BYTES,
    MAX_INSTALLED_COLLECTION_FACES,
    _installed_font_paths,
    css_matched_weight,
)
from services.svg_trusted_fonts import BUNDLED_FACES, FONT_DIRECTORY, FONT_FAMILY
from utils.svg_template_fonts import FONT_PATH

# Measure at high resolution to keep rounding in FreeType's basic layout engine
# small even on builds without libraqm.
_EM = 256
_FONT_ERRORS = (OSError, ValueError, KeyError, TTLibError, IndexError, struct.error)


@dataclass(frozen=True)
class _Face:
    path: Path
    index: int
    weight: int
    italic: bool
    variable: bool
    family: str
    installed: bool


def _names(font):
    for record in font["name"].names:
        # Localized family, full, PostScript, typographic and WWS names.
        if record.nameID in (1, 4, 6, 16, 21):
            try:
                yield record.toUnicode().strip().casefold()
            except (LookupError, UnicodeError):
                continue


@lru_cache(maxsize=1)
def _catalog():
    """Index only repository fonts and the existing bounded system font roots."""
    paths = [FONT_DIRECTORY / filename for _, _, filename in BUNDLED_FACES]
    paths.append(FONT_PATH)
    bundled = set(paths)
    try:
        paths.extend(_installed_font_paths())
    except (OSError, ValueError):
        pass
    catalog = {}
    for path in paths:
        try:
            if not 0 < path.stat().st_size <= MAX_FONT_BYTES:
                continue
            with path.open("rb") as stream:
                header = stream.read(12)
                count = struct.unpack_from(">I", header, 8)[0] if header[:4] == b"ttcf" else 1
            if not 0 < count <= MAX_INSTALLED_COLLECTION_FACES:
                continue
            for index in range(count):
                with TTFont(path, fontNumber=index, lazy=True) as font:
                    os2 = font.get("OS/2")
                    face = _Face(
                        path, index, int(getattr(os2, "usWeightClass", 400)),
                        bool(getattr(os2, "fsSelection", 0) & 1 or font["head"].macStyle & 2),
                        "fvar" in font and any(a.axisTag == "wght" for a in font["fvar"].axes),
                        font["name"].getDebugName(16) or font["name"].getDebugName(1) or "",
                        path not in bundled,
                    )
                    for name in set(_names(font)):
                        catalog.setdefault(name, []).append(face)
        except _FONT_ERRORS:
            continue
    return catalog


class Metrics:
    def __init__(self, face: _Face, weight: int, *, data: bytes | None = None):
        self.face = face
        # A cacheable registration measures exactly the bytes used in its key.
        self.font = ImageFont.FreeTypeFont(BytesIO(data) if data is not None else str(face.path),
                                           _EM, index=face.index)
        with TTFont(BytesIO(data) if data is not None else face.path, fontNumber=face.index, lazy=True) as font:
            if face.variable:
                axes = [max(a.minValue, min(weight, a.maxValue)) if a.axisTag == "wght"
                        else a.defaultValue for a in font["fvar"].axes]
                self.font.set_variation_by_axes(axes)
            cmap = font.getBestCmap() or {}
            hhea = font["hhea"]
            units = font["head"].unitsPerEm
            # Use the unhinted advance for static faces. Integer advances in
            # FreeType's basic engine accumulate rounding across a long span.
            if face.variable:
                self.coverage = frozenset(cmap)
                self.advances = {}
            else:
                widths = font["hmtx"].metrics
                self.advances = {cp: widths[name][0] / units for cp, name in cmap.items()}
                self.coverage = self.advances.keys()
            self.ascent = hhea.ascent / units
            self.descent = -hhea.descent / units
            self.leading = max(0, hhea.lineGap) / units
            os2 = font.get("OS/2")
            self.outer_ascent = max(self.ascent, getattr(os2, "usWinAscent", 0) / units)
            self.outer_descent = max(self.descent, getattr(os2, "usWinDescent", 0) / units)
        self._lock = Lock()

    def supports(self, text: str) -> bool:
        return all(ord(c) in self.coverage or c in "\t\n\u200c\u200d\ufe0e\ufe0f" for c in text)

    def measure(self, text: str) -> tuple[float, float, float, float, float]:
        """Return advance and ink bounds relative to the left baseline, in em."""
        advance = self.advances.get(ord(text)) if len(text) == 1 else None
        with self._lock:
            if advance is None:
                advance = self.font.getlength(text) / _EM
            left, top, right, bottom = self.font.getbbox(text, anchor="ls")
        return advance, left / _EM, top / _EM, right / _EM, bottom / _EM


_MEASUREMENT_HASHES: ContextVar[dict | None] = ContextVar("svg_measurement_hashes", default=None)


@contextmanager
def pinned_measurements(hashes):
    token = _MEASUREMENT_HASHES.set(hashes)
    try:
        yield
    finally:
        _MEASUREMENT_HASHES.reset(token)


@lru_cache(maxsize=16)
def _metrics(face: _Face, weight: int, digest: str | None = None) -> Metrics | None:
    data = None
    if digest is not None:
        data = face.path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("svg_template_extraction_font_changed")
    try:
        return Metrics(face, weight, data=data)
    except _FONT_ERRORS:
        return None


def resolve(family: str, weight: int, italic: bool = False, *, installed=False) -> Metrics | None:
    faces = _catalog().get(family.casefold(), ())
    if installed:
        faces = [f for f in faces if f.installed]
    if not faces:
        return None
    candidates = [f for f in faces if f.italic == italic] or faces
    match = css_matched_weight(weight, [weight if f.variable else f.weight for f in candidates])
    face = next(f for f in candidates if f.variable or f.weight == match)
    hashes = _MEASUREMENT_HASHES.get()
    digest = hashes.get(face.path) if hashes is not None else None
    if hashes is not None and digest is None:
        # An unanticipated family may render, but cannot populate a shared result.
        hashes.clear()
    return _metrics(face, weight if face.variable else face.weight, digest)


_SYMBOL_FAMILIES = ("Segoe UI Symbol", "Noto Sans Symbols 2", "Noto Sans Symbols", "DejaVu Sans")
_CJK_FAMILIES = ("Malgun Gothic", "Noto Sans KR", "Noto Sans CJK KR")


def measurement_fonts(pages: list[dict], hashes: dict) -> dict:
    """Fingerprint candidate faces, aliases and missing families without storing paths."""
    from PIL import __version__ as pillow_version
    from fontTools import __version__ as fonttools_version

    families = {"sans-serif", FONT_FAMILY, *_SYMBOL_FAMILIES, *_CJK_FAMILIES}

    def collect(value):
        if isinstance(value, dict):
            if isinstance(family := value.get("font_family"), str):
                families.add(family.strip())
            for child in value.values():
                collect(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                collect(child)

    collect(pages)
    catalog = _catalog()
    names = {family.casefold() for family in families}
    aliases = {face.family.casefold() for name in names for face in catalog.get(name, ())}
    faces = {}
    for name in sorted(names | aliases):
        faces[name] = []
        for face in catalog.get(name, ()):
            if face.path not in hashes:
                with face.path.open("rb") as stream:
                    hashes[face.path] = file_digest(stream, "sha256").hexdigest()
            faces[name].append((hashes[face.path], face.index, face.installed, face.family,
                                face.weight, face.italic, face.variable))
    return {"faces": faces, "pillow": pillow_version, "fonttools": fonttools_version,
            "freetype": ImageFont.core.freetype2_version}


def substitute(text: str, weight: int) -> tuple[str, Metrics] | None:
    """Explicit coverage for a known face's missing glyph, never a missing family."""
    if len(text) != 1 or not text.isprintable():
        return None
    if unicodedata.category(text)[0] in "PS":
        names = _SYMBOL_FAMILIES
    elif unicodedata.east_asian_width(text) in ("W", "F"):
        names = _CJK_FAMILIES
    else:
        return None
    for name in names:
        face = resolve(name, weight, installed=True)
        if face and face.supports(text):
            return name, face
    return None


def fallback(weight: int) -> Metrics | None:
    """Use a known face to estimate unverified text, never as proof of coverage."""
    return resolve(FONT_FAMILY, weight)
