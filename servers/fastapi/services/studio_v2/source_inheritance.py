"""Read slide ancestry from the open presentation without saving or modifying it."""
from __future__ import annotations

from collections import Counter

from pptx.oxml.ns import qn

from services.source_content.errors import SourceContentError
from services.source_content.pptx_image_colors import percentage
from services.source_content.pptx_picture_inheritance import PictureLayer, xml_true
from services.source_content.pptx_typography import (
    NS, PRESENTATION_PART, PptxTypographyResolver, placeholder_of,
)
from services.source_content.security import secure_xml


def picture_data(part, blip) -> dict:
    """Keep embedded alpha in the original bytes and the occurrence multiplier separate."""
    rid = blip.get(qn("r:embed"))
    if not rid:
        raise ValueError("Missing embedded picture")
    image = part.related_part(rid)
    opacity = 1.0
    for effect in blip.findall("a:alphaModFix", NS):
        if effect.get("amt") is not None:
            opacity = min(1.0, opacity * percentage(effect, "amt", maximum=None))
    data = {"kind": "image", "blob": image.blob, "mime": image.content_type, "opacity": opacity}
    rect = blip.getparent().find("a:srcRect", NS)
    if rect is not None:
        crop = {
            edge: percentage(rect, edge[0], minimum=-float("inf"), maximum=None)
            if rect.get(edge[0]) is not None else 0.0
            for edge in ("left", "top", "right", "bottom")
        }
        if any(crop.values()):
            data["crop"] = crop
    return data


def overridden(layer: PictureLayer, shape) -> bool:
    if shape.tag == qn("p:pic"):
        return layer.placeholder_overridden(shape)
    # A shape with a picture fill has nvSpPr instead of nvPicPr.
    ph = placeholder_of(shape)
    if ph is None:
        return False
    key = "type" if layer.kind == "master" else "idx"
    return any(
        node.get(key, "obj" if key == "type" else "0") == str(getattr(ph, key))
        for child in layer.descendants for node in child.findall(".//p:nvPr/p:ph", NS)
    )


class SlideInheritance(PptxTypographyResolver):
    """Adapt the package resolver's two lookup methods to already-open PPTX parts."""

    def __init__(self, deck, slide, px_per_pt: float, *, text_runs=False):
        self.text_runs = text_runs
        self.slide = slide
        self.layout = slide.slide_layout
        self.master = self.layout.slide_master
        self.px_per_pt = px_per_pt
        self.name = str(slide.part.partname)
        self.parts = {}
        self.links = {}
        self._roots = {PRESENTATION_PART: deck._element}
        for obj in (slide, self.layout, self.master):
            name = str(obj.part.partname)
            self._roots[name] = obj._element
            for rel in obj.part.rels.values():
                suffix = "/" + rel.reltype.rsplit("/", 1)[-1]
                if rel.is_external or suffix not in ("/slideLayout", "/slideMaster", "/theme", "/themeOverride"):
                    continue
                target = str(rel.target_part.partname)
                self.links[name, suffix] = target
                self.parts[target] = rel.target_part

    def _root(self, part_name):
        if part_name is None:
            return None
        if part_name not in self._roots:
            self._roots[part_name] = secure_xml(
                self.parts[part_name].blob, part_name=part_name.lstrip("/")
            )
        return self._roots[part_name]

    def _related_part(self, part_name, suffix):
        return self.links.get((part_name, suffix))

    def picture_layers(self):
        slide, layout = self.slide._element, self.layout._element
        if not xml_true(slide.get("showMasterSp", "true")):
            return
        if xml_true(layout.get("showMasterSp", "true")):
            yield self.master.shapes, PictureLayer(
                str(self.master.part.partname), "master", self.master._element, None, (layout, slide),
            )
        yield self.layout.shapes, PictureLayer(
            str(self.layout.part.partname), "layout", layout, None, (slide,),
        )

    def background(self):
        # Even a non-picture background on a descendant replaces the ancestor fill.
        for owner in (self.slide, self.layout, self.master):
            bg = owner._element.find("p:cSld/p:bg", NS)
            if bg is None:
                continue
            part = owner.part
            blip = bg.find("p:bgPr/a:blipFill/a:blip", NS)
            ref = bg.find("p:bgRef", NS)
            if ref is not None:
                idx = int(ref.get("idx", "0"))
                name = self._related_part(str(self.master.part.partname), "/theme")
                theme = self._root(name)
                if theme is None or idx in (0, 1000):
                    return None
                tag = "bgFillStyleLst" if idx > 1000 else "fillStyleLst"
                fills = theme.find(f"a:themeElements/a:fmtScheme/a:{tag}", NS)
                offset = idx - (1001 if idx > 1000 else 1)
                if fills is not None and 0 <= offset < len(fills):
                    blip = fills[offset].find("a:blip", NS)
                    part = self.parts[name]
            return picture_data(part, blip) if blip is not None else None
        return None

    def text_style(self, shape) -> dict:
        context = self.shape_context(shape, part_name=self.name)
        sizes = Counter()
        styles = []
        for paragraph in shape.findall("p:txBody/a:p", NS):
            for run in paragraph:
                if run.tag not in (qn("a:r"), qn("a:fld")):
                    continue
                weight = len("".join(run.findtext("a:t", "", NS).split()))
                if not weight:
                    continue
                style = context.run_style(run, paragraph)
                size = style["sizePt"]
                sizes[size] += weight
                styles.append((weight, style, run, paragraph))
        if not sizes:
            return {}

        # Weight visible characters rather than XML run counts. On ties prefer larger type.
        size = max(sizes, key=lambda pt: (sizes[pt], pt or 0))
        if size is None:
            return {}
        scale = context.text_body_layout(shape)["fontScalePct"] or 100.0
        result = {"font_px": size * self.px_per_pt * scale / 100.0}
        counts = {"bold": Counter(), "font_color": Counter(), "font_family": Counter()}
        runs = []
        for weight, style, run, paragraph in styles:
            if self.text_runs:
                color = self._text_color(context, run, paragraph)
                if runs and runs[-1][1] == color:
                    runs[-1][0] += weight
                else:
                    runs.append([weight, color])
            if style["sizePt"] != size:
                continue
            counts["bold"][style["bold"]] += weight
            family = style["fontFamily"]
            if family and not family.startswith("+"):
                counts["font_family"][family] += weight
            if not self.text_runs:
                color = self._text_color(context, run, paragraph)
            if color:
                counts["font_color"][color] += weight
        for key, counter in counts.items():
            if counter and max(counter.values()) > sizes[size] / 2:
                result[key] = counter.most_common(1)[0][0]
        # Non-space offsets survive wrapping. Keep one copy of each source string.
        if len(runs) > 1:
            result["color_runs"] = runs
        return result

    def _text_color(self, context, run, paragraph):
        for props in (run.find("a:rPr", NS), *context._paragraph_chain(paragraph)):
            if props is None:
                continue
            for fill in props:
                if fill.tag in (qn("a:noFill"), qn("a:gradFill"), qn("a:pattFill"), qn("a:blipFill")):
                    return None
                if fill.tag == qn("a:solidFill") and len(fill):
                    try:
                        color, alpha = self.image_color(fill[0], part_name=self.name)
                    except SourceContentError:
                        return None
                    return color if alpha == 1.0 else None
        return None
