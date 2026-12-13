"""Owner-local SVG preview fonts. The stored design case never contains font bytes."""
from __future__ import annotations

from base64 import b64encode
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

from defusedxml.ElementTree import fromstring
from fontTools import subset
from fontTools.ttLib import TTFont, TTLibError

from services.svg_templates.frame_fonts import font_asset_from_bytes, MAX_FONT_BYTES
from .font_metrics import resolve

_FAMILY = re.compile(r"[\w ().+-]{1,100}")
_NS = "{http://www.w3.org/2000/svg}"
_MAX_FACES = 48
_MAX_PACK = 16 * 1024 * 1024


def _subset(family, weight, chars):
    face = resolve(family, weight)
    if not face:
        raise ValueError("missing_font")
    # Never accept a path from the caller. Use only the bounded catalog used to typeset.
    file = Path(face.font.path)
    if not 0 < file.stat().st_size <= MAX_FONT_BYTES:
        raise ValueError("invalid_font_size")
    content = file.read_bytes()
    asset = font_asset_from_bytes(content, collection_index=face.font.index)
    if family.casefold() not in {v.casefold() for v in (asset.family, *asset.family_aliases)}:
        raise ValueError("unverified_family")
    with TTFont(BytesIO(content), fontNumber=asset.collection_index, recalcTimestamp=False) as font:
        if font["OS/2"].fsType & 0x0300:
            raise ValueError("font_subsetting_unsupported")
        codes = {ord(c) for c in chars if c not in "\n\r\t"}
        available = codes.intersection(font.getBestCmap() or {})
        if not available:
            raise ValueError("no_covered_glyphs")
        options = subset.Options()
        options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14, 16, 17]
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(unicodes=available)
        subsetter.subset(font)
        font.flavor = "woff"
        stream = BytesIO()
        font.save(stream)
    data = stream.getvalue()
    return {"family": family, "weight": weight, "sourceDigest": asset.digest,
            "woffDigest": sha256(data).hexdigest(), "data": b64encode(data).decode("ascii"),
            "missingGlyphs": len(codes - available)}


def preview_fonts(svgs) -> dict:
    """Build a shared font pack for trusted, local comparison output only."""
    requested = defaultdict(set)
    for svg in svgs:
        if not svg:
            continue
        root = fromstring(svg, forbid_dtd=True)
        for text in root.iter(_NS + "text"):
            for span in text.iter():
                # The renderer places a verified CSS family alias first when the
                # PowerPoint family is a weight-specific face name.
                family = (span.get("font-family") or text.get("font-family", "")).split(",", 1)[0].strip().strip("'")
                if not _FAMILY.fullmatch(family) or not span.text:
                    continue
                weight = span.get("font-weight", text.get("font-weight", "400"))
                if not weight.isdigit() or not 0 < int(weight) <= 1000:
                    continue
                requested[family, int(weight)].update(span.text)
                if len(requested) > _MAX_FACES:
                    raise ValueError("preview_face_limit")
    faces, unresolved, size = [], [], 0
    for (family, weight), chars in sorted(requested.items()):
        try:
            font = _subset(family, weight, chars)
        except (OSError, TTLibError, KeyError, ValueError, IndexError):
            unresolved.append({"family": family, "weight": weight})
            continue
        size += len(font["data"])
        if size > _MAX_PACK:
            raise ValueError("preview_font_size_limit")
        faces.append(font)
    return {"faces": faces, "unresolved": unresolved}
