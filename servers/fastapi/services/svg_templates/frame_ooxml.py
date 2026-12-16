"""Restricted faithful OOXML primitives for fixed template furniture.

Unsupported paint is reported, never replaced by a structural rectangle.
"""
from __future__ import annotations

import base64
import colorsys
import math
from io import BytesIO
from zipfile import ZipFile

from lxml import etree
from PIL import Image

from models.svg_template_frame import (HEADER_TEXT_KEYS, FrameRect, SvgTemplateAsset, SvgTemplateFrameElement,
                                       SvgTemplateHeaderParagraph, SvgTemplateHeaderTypography)
from services.source_content.pptx_extraction_constants import NS, R_NS
from services.source_content.pptx_geometry import _geometry
from services.source_content.pptx_package_parts import _relationship_map
from services.source_content.pptx_typography import PptxTypographyResolver
from services.source_content.security import secure_xml
from services.svg_templates.frame_fonts import bytes_digest, font_asset_for, measure_text, named_family_weight

SVG_NS = "http://www.w3.org/2000/svg"
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_777_216


def _crop_fractions(rect) -> tuple[int, int, int, int] | None:
    """``a:srcRect`` as (l, t, r, b) in 1/1000 percent, or None when it crops nothing."""
    if rect is None:
        return None
    values = tuple(int(rect.get(side, "0")) for side in ("l", "t", "r", "b"))
    if not any(values):
        return None
    # A negative value pads the picture; the raster contract cannot draw padding.
    if any(value < 0 for value in values) or values[0] + values[2] >= 100000 or values[1] + values[3] >= 100000:
        raise ValueError("svg_template_image_crop_unsupported")
    return values


def _encode_raster(image, image_format: str) -> bytes:
    """Fixed encoder settings, so processed bytes (and their digest) are reproducible."""
    output = BytesIO()
    if image_format == "PNG":
        image.save(output, format="PNG", optimize=False, compress_level=9)
    else:
        if image.mode not in {"RGB", "L"}:
            image = image.convert("RGB")
        image.save(output, format="JPEG", quality=95, subsampling=0, optimize=False, progressive=False)
    return output.getvalue()


#: Encoded bytes one frame image may keep. A frame's images travel inline in the
#: furniture attestation of every page, and the export bundle bounds that
#: attestation (1 MiB, base64 included): a larger image is re-encoded smaller here,
#: once, at registration, instead of failing the export of every deck.
EMBEDDED_IMAGE_BUDGET_BYTES = 512 * 1024


def fit_raster_budget(content: bytes, media_type: str) -> tuple[bytes, str]:
    """``(bytes, media_type)`` of at most ``EMBEDDED_IMAGE_BUDGET_BYTES``.

    Within budget the stored bytes are returned unchanged. Otherwise the raster is
    re-encoded with fixed settings (an opaque PNG becomes a JPEG; a PNG with
    alpha keeps its format), lowering the quality and then the size in fixed steps
    with the aspect ratio kept, so the same input always gives the same bytes."""
    if len(content) <= EMBEDDED_IMAGE_BUDGET_BYTES:
        return content, media_type
    with Image.open(BytesIO(content)) as source:
        image = source.copy()
    has_alpha = "A" in image.getbands() or "transparency" in image.info
    as_png = media_type == "image/png" and has_alpha
    if not as_png and image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    for scale in (1.0, .85, .7, .55, .4, .3, .2):
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        scaled = image if scale == 1.0 else image.resize(size, Image.LANCZOS)
        qualities = (None,) if as_png else (88, 80, 72)
        for quality in qualities:
            output = BytesIO()
            if as_png:
                scaled.save(output, format="PNG", optimize=False, compress_level=9)
            else:
                scaled.save(output, format="JPEG", quality=quality, subsampling=2, optimize=False,
                            progressive=False)
            if output.tell() <= EMBEDDED_IMAGE_BUDGET_BYTES:
                return output.getvalue(), "image/png" if as_png else "image/jpeg"
    raise ValueError("svg_template_image_bytes_exceeded")


def _luminance_table(bright: int, contrast: int) -> list[int]:
    """``a:lum`` as a 256-entry table: contrast about mid grey, then brightness."""
    gain, shift = 1 + contrast / 100000, bright / 100000
    return [min(255, max(0, round(((index / 255 - .5) * gain + .5 + shift) * 255))) for index in range(256)]


def process_raster(content: bytes, *, crop=None, luminance=None) -> bytes:
    """Crop (``crop`` from ``_crop_fractions``) and adjust (``luminance`` = (bright, contrast))
    PNG/JPEG bytes; the result keeps the source format."""
    with Image.open(BytesIO(content)) as source:
        image_format = source.format
        image = source.copy()
    if crop is not None:
        left, top, right, bottom = crop
        box = (round(image.width * left / 100000), round(image.height * top / 100000),
               image.width - round(image.width * right / 100000), image.height - round(image.height * bottom / 100000))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("svg_template_image_crop_unsupported")
        image = image.crop(box)
    if luminance is not None and any(luminance):
        table = _luminance_table(*luminance)
        if image.mode not in {"RGB", "RGBA", "L", "LA"}:
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
        bands = image.split()
        colour_bands = bands[:-1] if image.mode in {"RGBA", "LA"} else bands
        adjusted = [band.point(table) for band in colour_bands] + list(bands[len(colour_bands):])
        image = Image.merge(image.mode, adjusted)
    return _encode_raster(image, image_format)


def svg_node(name: str, **attributes) -> etree._Element:
    return etree.Element(f"{{{SVG_NS}}}{name}", nsmap={None: SVG_NS},
                         attrib={key.replace("_", "-"): str(value) for key, value in attributes.items()})


def xml_digest(node: etree._Element) -> str:
    return bytes_digest(etree.tostring(node, method="c14n"))


def _normalize_admitted_native_text(native, canvas, manifest):
    """Normalize only after original source admission; retain its authority digests."""
    from models.svg_template_frame import SvgTemplateNativeFixedTextNormalization
    from services.svg_templates.frame_fonts import artifact_digest
    from services.svg_templates.frame_native_text import validated_parts
    from services.svg_templates.frame_normalization import normalize_native_fixed_text_body

    body = secure_xml(native.tx_body_xml.encode(), part_name="admitted-native-fixed-text.xml")
    normalized, receipt = normalize_native_fixed_text_body(body)
    if receipt.removal_count:
        normalized_xml = etree.tostring(normalized, encoding="unicode", with_tail=False)
        evidence = SvgTemplateNativeFixedTextNormalization(
            rule_code=receipt.rule_code, removal_count=receipt.removal_count,
            legacy_digest=native.digest,
            source_tx_body_digest=bytes_digest(native.tx_body_xml.encode()),
            normalized_tx_body_digest=bytes_digest(normalized_xml.encode()))
        native = native.model_copy(update={"tx_body_xml": normalized_xml, "normalization_receipt": evidence})
        native = native.model_copy(update={"digest": artifact_digest(native)})
    validated_parts(native, canvas, manifest)
    return native


def shape_id(shape: etree._Element) -> str:
    marker = shape.find(".//p:cNvPr", NS)
    return marker.get("id", "unknown") if marker is not None else "unknown"


FLIP_PRESETS = frozenset({"rect", "roundRect", "ellipse", "line", "straightConnector1", "round2SameRect", "chevron", "rtTriangle"})


def own_flips(shape) -> tuple[bool, bool]:
    """(flipH, flipV) of the shape's own ``a:xfrm``."""
    xfrm = shape.find("p:spPr/a:xfrm", NS)
    if xfrm is None:
        return False, False
    return xfrm.get("flipH") in {"1", "true"}, xfrm.get("flipV") in {"1", "true"}


def flip_supported(shape) -> bool:
    """Whether a flip can be drawn as mirrored plain geometry: a text-free preset
    shape or connector. Pictures and text keep their flip unsupported (no transform
    attribute exists in the template SVG contract)."""
    if etree.QName(shape).localname not in {"sp", "cxnSp"} or shape.find(".//a:t", NS) is not None:
        return False
    geometry = shape.find("p:spPr/a:prstGeom", NS)
    return geometry is not None and geometry.get("prst") in FLIP_PRESETS


def shape_bounds(shape, typography, part, scale):
    geometry = _geometry(shape, inherited_shapes=typography.placeholder_shape_chain(shape, part_name=part))
    if not all(key in geometry for key in ("x", "y", "cx", "cy")):
        raise ValueError("svg_template_geometry_missing")
    if geometry.get("rotationDegrees", 0):
        raise ValueError("svg_template_transform_unsupported")
    if (geometry.get("flipH") or geometry.get("flipV")) and own_flips(shape) != (
            bool(geometry.get("flipH")), bool(geometry.get("flipV"))):
        # A flip inherited from a placeholder is never applied to the shape's own geometry.
        raise ValueError("svg_template_transform_unsupported")
    if any(own_flips(shape)) and not flip_supported(shape):
        raise ValueError("svg_template_transform_unsupported")
    return FrameRect(x=geometry["x"] / scale, y=geometry["y"] / scale,
                     width=geometry["cx"] / scale, height=geometry["cy"] / scale)


def _preset_color(name: str) -> str:
    """DrawingML preset colour (``dkBlue``, ``ltGray``, ``white``...) as RRGGBB.

    The preset names are the CSS colour names with ``dk``/``lt``/``med``
    abbreviating ``dark``/``light``/``medium``; an unknown name is unresolved.
    """
    from PIL import ImageColor
    css = name
    for short, full in (("dk", "dark"), ("lt", "light"), ("med", "medium")):
        if css.startswith(short) and len(css) > len(short) and css[len(short)].isupper():
            css = full + css[len(short):]
            break
    try:
        red, green, blue = ImageColor.getrgb(css.lower())[:3]
    except ValueError as error:
        raise ValueError("svg_template_color_unresolved") from error
    return f"{red:02X}{green:02X}{blue:02X}"


def _xfrm(properties, leaf=None):
    """The ``a:xfrm`` of a group or of a ``leaf`` shape; rotation is never supported and a
    flip only for a leaf that ``flip_supported`` can mirror in its geometry."""
    xfrm = properties.find("a:xfrm", NS) if properties is not None else None
    if xfrm is None:
        return None
    flipped = xfrm.get("flipH") in {"1", "true"} or xfrm.get("flipV") in {"1", "true"}
    if int(xfrm.get("rot", "0")) or (flipped and (leaf is None or not flip_supported(leaf))):
        raise ValueError("svg_template_transform_unsupported")
    return xfrm


def group_leaves(group, scale: float):
    """``[(leaf, FrameRect | None, error | None)]`` of a group, in paint order.

    Child coordinates are mapped through every enclosing group transform
    (``chOff``/``chExt`` to ``off``/``ext``: offset and scale only). A rotated
    or flipped group, or a leaf without a box, yields an error for the leaf
    so the caller can report or preserve it; nothing is guessed.
    """

    def mapping(node, outer):
        xfrm = _xfrm(node.find("p:grpSpPr", NS))
        if xfrm is None:
            raise ValueError("svg_template_geometry_missing")
        off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
        child_off, child_ext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
        if any(item is None for item in (off, ext, child_off, child_ext)):
            raise ValueError("svg_template_geometry_missing")
        sx = int(ext.get("cx")) / max(1, int(child_ext.get("cx")))
        sy = int(ext.get("cy")) / max(1, int(child_ext.get("cy")))
        inner = (int(off.get("x")) - int(child_off.get("x")) * sx, int(off.get("y")) - int(child_off.get("y")) * sy, sx, sy)
        ox, oy, osx, osy = outer
        return (ox + inner[0] * osx, oy + inner[1] * osy, inner[2] * osx, inner[3] * osy)

    leaves = []

    def walk(node, outer):
        try:
            transform = mapping(node, outer)
        except ValueError as error:
            leaves.append((node, None, str(error)))
            return
        for child in node:
            local = etree.QName(child).localname
            if local in {"nvGrpSpPr", "grpSpPr", "extLst"}:
                continue
            if local == "grpSp":
                walk(child, transform)
                continue
            try:
                xfrm = _xfrm(child.find("p:spPr", NS), child)
            except ValueError as error:
                leaves.append((child, None, str(error)))
                continue
            off, ext = (xfrm.find("a:off", NS), xfrm.find("a:ext", NS)) if xfrm is not None else (None, None)
            if off is None or ext is None:
                leaves.append((child, None, "svg_template_geometry_missing"))
                continue
            x, y, sx, sy = transform
            leaves.append((child, FrameRect(x=(x + int(off.get("x")) * sx) / scale, y=(y + int(off.get("y")) * sy) / scale,
                                            width=int(ext.get("cx")) * sx / scale, height=int(ext.get("cy")) * sy / scale),
                           None))

    walk(group, (0.0, 0.0, 1.0, 1.0))
    return leaves


def slide_number_field(shape) -> bool:
    """A plain shape whose only text is a slide-number field: the page number."""
    paragraphs = [p for p in shape.findall("p:txBody/a:p", NS) if p.find("a:r", NS) is not None
                  or p.find("a:fld", NS) is not None]
    if len(paragraphs) != 1:
        return False
    runs = [child for child in paragraphs[0] if etree.QName(child).localname in {"r", "fld"}]
    return len(runs) == 1 and etree.QName(runs[0]).localname == "fld" and runs[0].get("type") == "slidenum"


def _spacing(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def _adjust(geometry, name: str, default: int) -> int:
    """A preset's ``val`` adjust value; any other guide formula is not evaluated."""
    guide = geometry.find(f"a:avLst/a:gd[@name='{name}']", NS)
    formula = guide.get("fmla", f"val {default}") if guide is not None else f"val {default}"
    if not formula.startswith("val "):
        raise ValueError("svg_template_primitive_unsupported")
    return int(formula[4:])


def _num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


ARC_SEGMENTS_PER_QUARTER = 12


def _path_data(commands, bounds, flip_h, flip_v) -> str:
    """Format local-coordinate commands as absolute linear path data (``M``/``L``/``Z`` only,
    the template SVG contract) at ``bounds``.

    An ``("A", (cx, cy, rx, ry, start_deg, end_deg))`` command is an elliptical arc about an
    exact centre (angles grow clockwise on screen, as SVG's positive sweep), flattened into a
    fixed number of chords per quarter turn so the output is deterministic. A flip mirrors
    every point inside the box.
    """
    x, y, w, h = bounds.x, bounds.y, bounds.width, bounds.height
    points = []
    for command, values in commands:
        if command == "A":
            center_x, center_y, radius_x, radius_y, start, end = values
            steps = max(1, round(abs(end - start) / 90 * ARC_SEGMENTS_PER_QUARTER))
            for step in range(1, steps + 1):
                angle = math.radians(start + (end - start) * step / steps)
                points.append(("L", (center_x + radius_x * math.cos(angle), center_y + radius_y * math.sin(angle))))
        else:
            points.append((command, values))
    parts = []
    for command, (px, py) in points:
        if flip_h:
            px = w - px
        if flip_v:
            py = h - py
        parts.append(f"{command}{_num(x + px)} {_num(y + py)}")
    # A closing arc ends on the start point; Z closes the path.
    if len(parts) > 1 and parts[-1][1:] == parts[0][1:]:
        parts.pop()
    return " ".join(parts) + " Z"


def preset_path(preset: str, geometry, bounds, *, flip_h: bool = False, flip_v: bool = False) -> str:
    """Path data of a DrawingML preset, per its presetShapeDefinitions formulas.

    Absolute ``M``/``L``/``A``/``Z`` only (no transform, gradient or clip), so the
    template SVG contract holds and the adapter can move and scale it. A flip is
    drawn by mirroring the geometry itself.
    """
    w, h = bounds.width, bounds.height
    ss = min(w, h)
    if preset == "rtTriangle":
        return _path_data([("M", (0, 0)), ("L", (w, h)), ("L", (0, h))], bounds, flip_h, flip_v)
    if preset == "chevron":
        a = min(max(0, _adjust(geometry, "adj", 50000)), 100000 * w / ss if ss else 0)
        x1 = ss * a / 100000
        x2 = w - x1
        points = [(0, 0), (x2, 0), (w, h / 2), (x2, h), (0, h), (x1, h / 2)]
        commands = [("M" if index == 0 else "L", point) for index, point in enumerate(points)]
        return _path_data(commands, bounds, flip_h, flip_v)
    if preset == "ellipse":
        # One full turn from the leftmost point, over the top.
        commands = [("M", (0, h / 2)), ("A", (w / 2, h / 2, w / 2, h / 2, 180, 540))]
        return _path_data(commands, bounds, flip_h, flip_v)
    if preset == "round2SameRect":
        top = ss * min(max(0, _adjust(geometry, "adj1", 16667)), 50000) / 100000
        bottom = ss * min(max(0, _adjust(geometry, "adj2", 0)), 50000) / 100000
        commands = [("M", (top, 0)), ("L", (w - top, 0))]
        if top > 0:
            commands.append(("A", (w - top, top, top, top, -90, 0)))
        commands.append(("L", (w, h - bottom)))
        if bottom > 0:
            commands.append(("A", (w - bottom, h - bottom, bottom, bottom, 0, 90)))
        commands.append(("L", (bottom, h)))
        if bottom > 0:
            commands.append(("A", (bottom, h - bottom, bottom, bottom, 90, 180)))
        commands.append(("L", (0, top)))
        if top > 0:
            commands.append(("A", (top, top, top, top, 180, 270)))
        return _path_data(commands, bounds, flip_h, flip_v)
    raise ValueError("svg_template_primitive_unsupported")


PATH_PRESETS = frozenset({"round2SameRect", "chevron", "ellipse", "rtTriangle"})
LINE_PRESETS = frozenset({"line", "straightConnector1"})


class OoxmlFrameContext:
    def __init__(self, package: ZipFile, typography: PptxTypographyResolver, canvas, font_manifest):
        self.package = package
        self.typography = typography
        self.canvas = canvas
        self.scale = canvas.emu_per_unit
        self.font_manifest = font_manifest
        self.assets: dict[str, SvgTemplateAsset] = {}
        self.required_families: set[str] = set()
        self.native_fixed_text_layout = False
        self.source_digest = ""
        self.font_substitutions = {}
        self.substituted_families: set[str] = set()

    def resolve_face(self, family: str, bold: bool) -> tuple[str, int]:
        """The face fixed text is drawn with: the explicit substitute, if any."""
        record = self.font_substitutions.get(family.casefold())
        if record is not None:
            self.substituted_families.add(family.casefold())
            return record.target_family, self.substitute_weight(record, bold)
        weight = named_family_weight(family, 700 if bold else 400, self.font_manifest.assets)
        return family, weight

    def substitute_weight(self, record, bold: bool) -> int:
        """A substitution names one weight per source family; bold text of the family keeps its
        emphasis through the substitute's bold face, where the substitute has one."""
        if bold and record.target_weight < 700:
            try:
                font_asset_for(self.font_manifest, record.target_family, 700)
                return 700
            except ValueError:
                pass
        return record.target_weight

    def background_image(self, fill, part, element_id):
        """A background ``a:blipFill`` as one full-canvas ``<image>``: the crop
        (``a:srcRect``) and brightness/contrast (``a:lum``) are applied to the
        raster here, so the SVG itself needs no clip, transform or filter."""
        blip = fill.find("a:blip", NS)
        if blip is None:
            raise ValueError("svg_template_background_unsupported")
        luminance = None
        for child in blip:
            if etree.QName(child).localname == "extLst":
                continue  # metadata (useLocalDpi...): no effect on the pixels
            if etree.QName(child).localname != "lum" or luminance is not None or len(child):
                raise ValueError("svg_template_image_effect_unsupported")
            luminance = (int(child.get("bright", "0")), int(child.get("contrast", "0")))
        for child in fill:
            name = etree.QName(child).localname
            if name == "stretch":
                edges = child.find("a:fillRect", NS)
                if edges is not None and any(int(value) for value in edges.attrib.values()):
                    raise ValueError("svg_template_background_unsupported")
            elif name not in {"blip", "srcRect"}:
                raise ValueError("svg_template_background_unsupported")
        if fill.find("a:stretch", NS) is None:
            raise ValueError("svg_template_background_unsupported")
        crop = _crop_fractions(fill.find("a:srcRect", NS))
        relation = _relationship_map(self.package, part).get(blip.get(f"{{{R_NS}}}embed", ""))
        if relation is None or not relation[1].endswith("/image"):
            raise ValueError("svg_template_image_reference_invalid")
        content = self.package.read(relation[0])
        if len(content) > MAX_IMAGE_BYTES:
            raise ValueError("svg_template_image_bytes_exceeded")
        try:
            with Image.open(BytesIO(content)) as image:
                if image.format not in {"PNG", "JPEG"}:
                    raise ValueError("svg_template_image_format_unsupported")
                if image.width * image.height > MAX_IMAGE_PIXELS or max(image.size) > 8192:
                    raise ValueError("svg_template_image_pixels_exceeded")
                media_type = "image/png" if image.format == "PNG" else "image/jpeg"
                image.verify()
            if crop is not None or (luminance is not None and any(luminance)):
                content = process_raster(content, crop=crop, luminance=luminance)
                if len(content) > MAX_IMAGE_BYTES:
                    raise ValueError("svg_template_image_bytes_exceeded")
            content, media_type = fit_raster_budget(content, media_type)
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError("svg_template_image_invalid") from error
        canvas_width, canvas_height = self.canvas.width_px, self.canvas.height_px
        if abs(canvas_width / canvas_height - width / height) > .005:
            raise ValueError("svg_template_image_stretch_unsupported")
        digest = bytes_digest(content)
        asset = SvgTemplateAsset(asset_id="image-" + digest[7:23], digest=digest, media_type=media_type,
            data_base64=base64.b64encode(content).decode("ascii"), width=width, height=height)
        self.assets[asset.asset_id] = asset
        return svg_node("image", id=element_id, x=0, y=0, width=round(canvas_width), height=round(canvas_height),
                        href=f"data:{media_type};base64,{asset.data_base64}", preserveAspectRatio="xMidYMid meet")

    def root(self, part):
        return secure_xml(self.package.read(part), part_name=part)

    def related(self, part, suffix):
        return next((target for target, kind in _relationship_map(self.package, part).values()
                     if kind.endswith(suffix)), None)

    def ancestry(self, slide_part):
        layout = self.related(slide_part, "/slideLayout")
        master = self.related(layout, "/slideMaster") if layout else None
        return tuple(part for part in (slide_part, layout, master) if part)

    def theme(self, slide_part):
        ancestry = self.ancestry(slide_part)
        master = next((p for p in ancestry if "/slideMasters/" in p), None)
        if master is None and "/slideMasters/" in slide_part:
            master = slide_part
        if master is None and "/slideLayouts/" in slide_part:
            master = self.related(slide_part, "/slideMaster")
        theme = self.related(master, "/theme") if master else None
        return self.root(theme) if theme else None

    def color(self, node, part, *, placeholder=None):
        if node is None:
            raise ValueError("svg_template_color_unresolved")
        local = etree.QName(node).localname
        if local == "solidFill":
            node = next(iter(node), None)
            return self.color(node, part, placeholder=placeholder)
        local = etree.QName(node).localname
        if local == "srgbClr":
            raw = node.get("val", "")
        elif local == "sysClr":
            raw = node.get("lastClr", "")
        elif local == "prstClr":
            raw = _preset_color(node.get("val", ""))
        elif local == "schemeClr":
            token = node.get("val", "")
            if token == "phClr" and placeholder is not None:
                raw = placeholder.lstrip("#")
            else:
                mapping = dict(bg1="lt1", tx1="dk1", bg2="lt2", tx2="dk2")
                for source in reversed(self.ancestry(part)):
                    root = self.root(source)
                    for color_map in root.findall("p:clrMap", NS) + root.findall("p:clrMapOvr/a:overrideClrMapping", NS):
                        mapping.update(color_map.attrib)
                token = mapping.get(token, token)
                theme = self.theme(part)
                value = theme.find(f"a:themeElements/a:clrScheme/a:{token}", NS) if theme is not None else None
                raw = self.color(next(iter(value), None), part).lstrip("#") if value is not None else ""
        else:
            raise ValueError("svg_template_color_unsupported")
        if len(raw) != 6 or any(c not in "0123456789abcdefABCDEF" for c in raw):
            raise ValueError("svg_template_color_unresolved")
        rgb = [int(raw[index:index + 2], 16) / 255 for index in (0, 2, 4)]
        for operation in node:
            name = etree.QName(operation).localname
            value = int(operation.get("val", "0")) / 100000
            if name in {"lumMod", "lumOff"}:
                hue, light, saturation = colorsys.rgb_to_hls(*rgb)
                light = light * value if name == "lumMod" else light + value
                rgb = list(colorsys.hls_to_rgb(hue, min(1, max(0, light)), saturation))
            elif name in {"tint", "shade"}:
                rgb = [channel * value + (1 - value if name == "tint" else 0) for channel in rgb]
            elif name == "alpha" and value == 1:
                continue
            else:
                raise ValueError("svg_template_color_transform_unsupported")
        return "#" + "".join(f"{round(min(1, max(0, c)) * 255):02X}" for c in rgb)

    def fill(self, shape, part, kind="fill"):
        chain = (shape,) + tuple(item for _, item in self.typography.placeholder_shape_chain(shape, part_name=part))
        for candidate in chain:
            properties = candidate.find("p:spPr", NS)
            if kind == "line":
                properties = properties.find("a:ln", NS) if properties is not None else None
            if properties is not None:
                for child in properties:
                    name = etree.QName(child).localname
                    if name == "noFill":
                        return "none", properties
                    if name == "solidFill":
                        return self.color(child, part), properties
                    if name in {"gradFill", "pattFill", "blipFill", "grpFill"}:
                        raise ValueError("svg_template_paint_unsupported")
            style = candidate.find("p:style/a:" + ("lnRef" if kind == "line" else "fillRef"), NS)
            if style is not None:
                index = int(style.get("idx", "0"))
                if index == 0:
                    return "none", properties
                theme = self.theme(part)
                category = "lnStyleLst" if kind == "line" else "fillStyleLst"
                choices = theme.find("a:themeElements/a:fmtScheme/a:" + category, NS) if theme is not None else None
                if choices is None or index > len(choices) or index < 1:
                    raise ValueError("svg_template_style_unresolved")
                selected = choices[index - 1]
                paint = selected.find("a:solidFill", NS) if kind == "line" else selected
                if paint is None or etree.QName(paint).localname != "solidFill":
                    raise ValueError("svg_template_paint_unsupported")
                placeholder = self.color(next(iter(style), None), part)
                return self.color(paint, part, placeholder=placeholder), selected
        return "none", None

    def text_svg(self, shape, part, bounds, dynamic_key, *, header_text=False):
        context = self.typography.shape_context(shape, part_name=getattr(self, "source_slide_part", part))
        body = shape.find("p:txBody", NS)
        if body is None:
            raise ValueError("svg_template_text_missing")
        paragraphs = body.findall("a:p", NS)
        # body_properties contains inherited placeholders only. The resolver
        # includes the local bodyPr first, preserving explicit zero insets and
        # local noAutofit overrides even when the element has no children.
        body_layout = context.text_body_layout(shape)
        if body_layout["vertical"] != "horz" or body_layout["rotationDegrees"] not in {None, 0}:
            raise ValueError("svg_template_text_direction_unsupported")
        # PowerPoint stores what auto-fit produced: a shape-fit box already has
        # the fitted size, and a shrink-on-overflow body records its font
        # scale and line-spacing reduction. Both are drawn as PowerPoint shows them.
        font_scale, line_scale = 1.0, 1.0
        if body_layout["autoFit"] == "normal":
            font_scale = (body_layout.get("fontScalePct") or 100.0) / 100
            line_scale = 1 - (body_layout.get("lineSpaceReductionPct") or 0.0) / 100
            if not (0 < font_scale <= 1 and 0 < line_scale <= 1):
                raise ValueError("svg_template_text_autofit_unsupported")
        elif body_layout["autoFit"] not in {None, "none", "shape"}:
            raise ValueError("svg_template_text_autofit_unsupported")
        left, right = body_layout["marginLeftEmu"] / self.scale, body_layout["marginRightEmu"] / self.scale
        top, bottom = body_layout["marginTopEmu"] / self.scale, body_layout["marginBottomEmu"] / self.scale
        local_body = body.find("a:bodyPr", NS)
        unwrapped = local_body is not None and local_body.get("wrap") == "none"
        lines = []
        # Per line, beyond (runs, align): the gap above it (the previous paragraph's
        # space after plus this one's space before), the line-box height set by the
        # paragraph's own line spacing, and the x offset of marL + indent.
        line_extras = []
        header_paragraphs = []
        used = set()
        for paragraph in paragraphs:
            ppr = paragraph.find("a:pPr", NS)
            # Bullet formatting (buClrTx, buSzTx, buFontTx) only matters when a
            # bullet is drawn; an empty tab list sets no stop.
            if ppr is not None:
                bullet = ppr.find("a:buNone", NS) is None and any(
                    ppr.find("a:" + name, NS) is not None for name in ("buChar", "buAutoNum", "buBlip"))
                tabs = ppr.find("a:tabLst", NS)
                # An unused tab-stop list is inert formatting, common in saved
                # reference decks. Actual tabs still need a tab-aware layout.
                has_tabs = any("\t" in (node.text or "") for node in paragraph.findall(".//a:t", NS))
                if bullet or (tabs is not None and len(tabs) and has_tabs):
                    raise ValueError("svg_template_text_paragraph_unsupported")
            runs = []
            for run in paragraph:
                if etree.QName(run).localname not in {"r", "fld", "br"}:
                    continue
                if etree.QName(run).localname == "br":
                    raise ValueError("svg_template_text_soft_break_unsupported")
                run_props = run.find("a:rPr", NS)
                if run_props is not None and any(run_props.get(key, default) != default
                        for key, default in (("baseline", "0"), ("cap", "none"),
                                             ("u", "none"), ("strike", "noStrike"))):
                    raise ValueError("svg_template_text_decoration_unsupported")
                # Character spacing (hundredths of a point) becomes letter-spacing.
                spacing = int(run_props.get("spc", "0")) / 100 * 12700 / self.scale if run_props is not None else 0.0
                if not -20 <= spacing <= 20:
                    raise ValueError("svg_template_text_decoration_unsupported")
                style = context.run_style(run, paragraph)
                family = style.get("fontFamily")
                if not family or not style.get("sizePt") or style.get("italic"):
                    raise ValueError("svg_template_font_style_unresolved")
                family, weight = self.resolve_face(family, bool(style.get("bold")))
                self.required_families.add(family)
                asset = font_asset_for(self.font_manifest, family, weight)
                text = "".join(run.itertext()) if run.find("a:t", NS) is None else run.find("a:t", NS).text or ""
                size = float(style["sizePt"]) * font_scale * 12700 / self.scale
                width, ascent, descent = measure_text(asset, text, size)
                width += spacing * len(text)
                used.add(asset.asset_id)
                # Resolve inherited run paint, rather than changing scheme colors to black.
                color = style.get("color")
                if color is None:
                    chain = [run.find("a:rPr", NS), *context._paragraph_chain(paragraph)]
                    paint = next((p.find("a:solidFill", NS) for p in chain if p is not None and p.find("a:solidFill", NS) is not None), None)
                    color = self.color(paint, part) if paint is not None else None
                if not color:
                    raise ValueError("svg_template_text_color_unresolved")
                if not color.startswith("#"):
                    color = "#" + color
                runs.append((text, size, asset, width, ascent, descent, color, spacing))
            if not runs:
                continue
            if not header_text and dynamic_key in HEADER_TEXT_KEYS and len(paragraphs) == 1 and len(runs) > 1:
                # A page's own title or path replaces the source's text as a whole:
                # it keeps the first run's face, size and colour.
                runs = runs[:1]
            if dynamic_key and not header_text and (len(paragraphs) != 1 or len(runs) != 1):
                raise ValueError("svg_template_dynamic_rich_text_unsupported")
            layout = context.paragraph_layout(paragraph)
            align = layout.get("alignment") or "l"
            indent_emu = (layout.get("marginLeftEmu") or 0) + (layout.get("indentEmu") or 0)
            if (layout.get("marginLeftEmu") or layout.get("indentEmu")) and (align != "l" or indent_emu < 0):
                # Only a left-aligned first line has an unambiguous start.
                raise ValueError("svg_template_text_spacing_unsupported")
            natural = max(run[4] + run[5] for run in runs)
            line_pt, line_pct = layout.get("lineSpacingPt"), layout.get("lineSpacingPct")
            box = None
            if line_pt:
                box = line_pt * 12700 / self.scale
            elif line_pct not in {None, 100.0}:
                box = natural * line_pct / 100

            def gap(points, percent, natural=natural):
                if points:
                    return points * 12700 / self.scale
                return natural * percent / 100 if percent else 0.0

            lines.append((runs, align))
            header_paragraphs.append(SvgTemplateHeaderParagraph(
                line_spacing=(line_pct or 100.0) / 100 * line_scale,
                line_height=line_pt * 12700 / self.scale * line_scale if line_pt else None,
                space_before=gap(layout.get("spaceBeforePt"), layout.get("spaceBeforePct")),
                space_after=gap(layout.get("spaceAfterPt"), layout.get("spaceAfterPct")),
                offset=indent_emu / self.scale if indent_emu else 0.0, alignment=align, run_count=len(runs)))
            line_extras.append({
                "before": gap(layout.get("spaceBeforePt"), layout.get("spaceBeforePct")),
                "after": gap(layout.get("spaceAfterPt"), layout.get("spaceAfterPct")),
                "box": box, "natural": natural, "offset": indent_emu / self.scale if indent_emu else 0.0})
        if not lines:
            raise ValueError("svg_template_text_empty")
        # PowerPoint ignores the first paragraph's space before and the last one's space after.
        gaps = [0.0 if index == 0 else extra["before"] + line_extras[index - 1]["after"]
                for index, extra in enumerate(line_extras)]
        line_heights = [(extra["natural"] if extra["box"] is None else extra["box"]) * (line_scale if index else 1)
                        for index, extra in enumerate(line_extras)]
        # Line spacing beyond the font's own line height adds its surplus above the baseline.
        lifts = [0.0 if extra["box"] is None else max(0.0, extra["box"] - extra["natural"])
                 for extra in line_extras]
        total_height = sum(line_heights) + sum(gaps)
        available_height = bounds.height - top - bottom
        # A shape-fit box grows to its text in PowerPoint; a taller line box
        # (a substituted face's metrics) is centred on the anchor instead.
        if total_height > available_height + .1 and body_layout["autoFit"] != "shape":
            raise ValueError("svg_template_text_overflow")
        anchor = body_layout["anchor"]
        if anchor not in {"t", "ctr", "b"}:
            raise ValueError("svg_template_text_anchor_unsupported")
        if header_text:
            self.header_typography = SvgTemplateHeaderTypography(paragraphs=tuple(header_paragraphs), anchor=anchor)
        y = bounds.y + top + ({"t": 0, "ctr": .5, "b": 1}[anchor] * (available_height - total_height))
        group = svg_node("g")
        for index, ((runs, align), height) in enumerate(zip(lines, line_heights, strict=True)):
            y += gaps[index]
            offset = line_extras[index]["offset"]
            width = sum(run[3] for run in runs)
            available_width = bounds.width - left - right - offset
            # An unwrapped box never breaks its line: its stored width is only what
            # the last editor measured, and a substituted face may run past it.
            if (width > available_width + .1 and not unwrapped) or align not in {"l", "ctr", "r"}:
                raise ValueError("svg_template_text_overflow")
            x = bounds.x + left + offset + {"l": 0, "ctr": .5, "r": 1}[align] * (available_width - width)
            baseline = y + lifts[index] + max(run[4] for run in runs)
            # One text per line: the runs of a line are tspans of it, so the
            # PPTX export writes one text box with several runs that flow in
            # the viewer's own metrics, instead of one box per run placed at
            # measured offsets (which overlap when a viewer's advances differ).
            text, size, asset, _, _, _, color, spacing = runs[0]
            node = svg_node("text", x=x, y=baseline, font_family=asset.family,
                            font_weight=asset.weight, font_size=size, fill=color)
            if spacing:
                node.set("letter-spacing", _spacing(spacing))
            node.text = text
            if len(runs) > 1:
                # Spaces at run edges are measured; keep them as written.
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            for text, size, asset, _, _, _, color, spacing in runs[1:]:
                span = svg_node("tspan", font_family=asset.family, font_weight=asset.weight,
                                font_size=size, fill=color)
                # Set explicitly: a tspan would otherwise inherit the first run's spacing.
                span.set("letter-spacing", _spacing(spacing))
                span.text = text
                node.append(span)
            group.append(node)
            y += height
        self.grown_bounds = None
        if unwrapped:
            # The box grows to the text it holds, on the side its alignment lets it run over.
            overrun = max(sum(run[3] for run in runs) + extra["offset"]
                          for (runs, _), extra in zip(lines, line_extras, strict=True)) - (bounds.width - left - right)
            if overrun > .1:
                share = {"l": 0, "ctr": .5, "r": 1}[lines[0][1]]
                bounds = FrameRect(x=bounds.x - overrun * share, y=bounds.y,
                                   width=bounds.width + overrun, height=bounds.height)
                self.grown_bounds = bounds
        region_offset = line_extras[0]["offset"]
        region = FrameRect(x=bounds.x + left + region_offset, y=bounds.y + top,
                           width=max(0, bounds.width - left - right - region_offset), height=max(0, available_height))
        return group, tuple(sorted(used)), region, lines[0][1]

    def emit(self, shape, part, *, element_id, dynamic_key=None, bounds=None, text_only=False, header_text=False):
        """One fixed shape as an SVG element; ``text_only`` draws only the text of
        a shape whose paint is preserved separately (as an image)."""
        self.header_typography = None
        if bounds is None:
            bounds = shape_bounds(shape, self.typography, part, self.scale)
        if dynamic_key is None and slide_number_field(shape):
            dynamic_key = "page_number"
        if self.native_fixed_text_layout and dynamic_key is not None:
            from services.svg_templates.frame_header_typography import dynamic_element_id, dynamic_source_identity
            element_id = dynamic_element_id(dynamic_source_identity(
                dynamic_key, part, shape_id(shape), xml_digest(shape)))
        kind = etree.QName(shape).localname
        for name in ("effectLst", "effectDag", "scene3d", "sp3d", "custGeom"):
            if shape.find(".//a:" + name, NS) is not None:
                node = shape.find(".//a:" + name, NS)
                if len(node) or name not in {"effectLst", "effectDag"}:
                    raise ValueError("svg_template_effect_unsupported")
        used = ()
        text_region, text_align = None, "l"
        if kind == "pic":
            crop = _crop_fractions(shape.find("p:blipFill/a:srcRect", NS))
            blip = shape.find("p:blipFill/a:blip", NS)
            if blip is None or any(etree.QName(child).localname != "extLst" for child in blip):
                raise ValueError("svg_template_image_effect_unsupported")
            relation = _relationship_map(self.package, part).get(blip.get(f"{{{R_NS}}}embed", ""))
            if relation is None or not relation[1].endswith("/image"):
                raise ValueError("svg_template_image_reference_invalid")
            content = self.package.read(relation[0])
            if len(content) > MAX_IMAGE_BYTES:
                raise ValueError("svg_template_image_bytes_exceeded")
            try:
                with Image.open(BytesIO(content)) as image:
                    if image.format not in {"PNG", "JPEG"}:
                        raise ValueError("svg_template_image_format_unsupported")
                    if image.width * image.height > MAX_IMAGE_PIXELS or max(image.size) > 8192:
                        raise ValueError("svg_template_image_pixels_exceeded")
                    media_type = "image/png" if image.format == "PNG" else "image/jpeg"
                    width, height = image.size
                    image.verify()
            except (OSError, Image.DecompressionBombError) as error:
                raise ValueError("svg_template_image_invalid") from error
            if crop is not None:
                # The cropped raster is what the template draws; uncropped bytes stay as stored.
                content = process_raster(content, crop=crop)
                if len(content) > MAX_IMAGE_BYTES:
                    raise ValueError("svg_template_image_bytes_exceeded")
                with Image.open(BytesIO(content)) as image:
                    width, height = image.size
            content, media_type = fit_raster_budget(content, media_type)
            if len(content) != len(self.package.read(relation[0])) or crop is not None:
                with Image.open(BytesIO(content)) as image:
                    width, height = image.size
            digest = bytes_digest(content)
            if bounds.height <= 0 or abs(bounds.width / bounds.height - width / height) > .005:
                raise ValueError("svg_template_image_stretch_unsupported")
            asset = SvgTemplateAsset(asset_id="image-" + digest[7:23], digest=digest, media_type=media_type,
                data_base64=base64.b64encode(content).decode("ascii"), width=width, height=height)
            self.assets[asset.asset_id] = asset
            node = svg_node("image", x=bounds.x, y=bounds.y, width=round(bounds.width), height=round(bounds.height),
                            href=f"data:{media_type};base64,{asset.data_base64}", preserveAspectRatio="xMidYMid meet")
            output_kind = "image"
        elif kind in {"sp", "cxnSp"}:
            geometry = shape.find("p:spPr/a:prstGeom", NS)
            preset = geometry.get("prst") if geometry is not None else None
            has_text = shape.find("p:txBody", NS) is not None
            if has_text and shape.find(".//a:t", NS) is not None:
                if not text_only:
                    try:
                        fill, _ = self.fill(shape, part)
                        stroke, _ = self.fill(shape, part, "line")
                    except ValueError as error:
                        raise ValueError("svg_template_text_shape_paint_unsupported") from error
                    if fill != "none" or stroke != "none":
                        raise ValueError("svg_template_text_shape_paint_unsupported")
                node, used, text_region, text_align = self.text_svg(shape, part, bounds, dynamic_key,
                                                                  header_text=header_text)
                bounds = self.grown_bounds or bounds
                output_kind = "text"
            elif preset in {"rect", "roundRect", "line"} | PATH_PRESETS | LINE_PRESETS or kind == "cxnSp":
                if preset not in {"rect", "roundRect", "line", None} | PATH_PRESETS | LINE_PRESETS:
                    raise ValueError("svg_template_primitive_unsupported")
                fill, _ = self.fill(shape, part)
                stroke, line = self.fill(shape, part, "line")
                if line is not None and (line.find("a:prstDash", NS) is not None
                        and line.find("a:prstDash", NS).get("val") != "solid"
                        or line.find("a:custDash", NS) is not None
                        or any(line.find("a:" + n, NS) is not None and line.find("a:" + n, NS).get("type", "none") != "none"
                               for n in ("headEnd", "tailEnd"))):
                    raise ValueError("svg_template_line_style_unsupported")
                stroke_width = float(line.get("w", "12700")) / self.scale if line is not None else 0
                if preset in {"rect", "roundRect"}:
                    node = svg_node("rect", x=bounds.x, y=bounds.y, width=bounds.width, height=bounds.height,
                                    fill=fill, stroke=stroke, stroke_width=stroke_width)
                    if preset == "roundRect":
                        # adj is the corner radius as 1/100000 of the shorter side (default 16667).
                        guide = geometry.find("a:avLst/a:gd[@name='adj']", NS)
                        formula = guide.get("fmla", "val 16667") if guide is not None else "val 16667"
                        if not formula.startswith("val "):
                            raise ValueError("svg_template_primitive_unsupported")
                        radius = min(bounds.width, bounds.height) * min(50000, max(0, int(formula[4:]))) / 100000
                        node.set("rx", str(radius))
                        node.set("ry", str(radius))
                    output_kind = "rect"
                elif preset in PATH_PRESETS:
                    flip_h, flip_v = own_flips(shape)
                    node = svg_node("path", d=preset_path(preset, geometry, bounds, flip_h=flip_h, flip_v=flip_v),
                                    fill=fill, stroke=stroke, stroke_width=stroke_width)
                    output_kind = "path"
                else:
                    # A flip swaps the endpoints: flipH runs right to left, flipV bottom to top.
                    flip_h, flip_v = own_flips(shape)
                    left, right = (bounds.x + bounds.width, bounds.x) if flip_h else (bounds.x, bounds.x + bounds.width)
                    top, bottom = (bounds.y + bounds.height, bounds.y) if flip_v else (bounds.y, bounds.y + bounds.height)
                    node = svg_node("line", x1=left, y1=top, x2=right, y2=bottom, stroke=stroke, stroke_width=stroke_width)
                    output_kind = "line"
            else:
                raise ValueError("svg_template_primitive_unsupported")
        else:
            raise ValueError("svg_template_primitive_unsupported")
        node.set("id", element_id)
        for index, child in enumerate(node.iterdescendants()):
            child.set("id", f"{element_id}-child-{index}")
        element = SvgTemplateFrameElement(element_id=element_id, source_part=part,
            source_shape_id=shape_id(shape), source_xml_digest=xml_digest(shape), kind=output_kind,
            bounds=bounds, svg=etree.tostring(node, encoding="unicode"), dynamic_key=dynamic_key,
            font_asset_ids=used, text_region=text_region, text_align=text_align,
            header_typography=self.header_typography,
            anchor_x="right" if bounds.x > self.canvas.width_px * .65 else "left",
            anchor_y="bottom" if bounds.y >= self.canvas.height_px * .7 else "top",
            size_policy="span-between-anchors" if output_kind in {"rect", "line"} and bounds.width >= self.canvas.width_px * .65
                else "aspect-locked" if output_kind == "image" else "physical-fixed")
        if self.native_fixed_text_layout and output_kind == "text" and dynamic_key is None:
            from services.svg_templates.frame_native_text import extract_native_fixed_text
            source_context = self.typography.shape_context(shape, part_name=getattr(self, "source_slide_part", part))
            native = extract_native_fixed_text(shape, element, self.canvas, self.font_manifest, self.source_digest,
                source_text_context=source_context)
            native = _normalize_admitted_native_text(native, self.canvas, self.font_manifest)
            element = element.model_copy(update={"native_fixed_text": native})
        return element
