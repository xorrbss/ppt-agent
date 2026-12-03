"""Resolve picture-bearing ancestors without classifying repeated art as decoration."""

from dataclasses import dataclass
from zipfile import ZipFile

from lxml import etree

from services.source_content.errors import MANIFEST_INVALID, SourceContentError
from services.source_content.pptx_extraction_constants import NS
from services.source_content.pptx_package_parts import _relationship_map
from services.source_content.security import secure_xml


def xml_true(value: str) -> bool:
    return value.lower() in {"1", "true", "on"}


def shape_hidden(element: etree._Element) -> bool:
    # Only the shape's own nonvisual properties, never a descendant picture's.
    properties = element.find("./*/p:cNvPr", namespaces=NS)
    return properties is not None and xml_true(properties.get("hidden", "false"))


@dataclass(frozen=True)
class PictureLayer:
    part: str
    kind: str
    root: etree._Element
    suppression: str | None
    descendants: tuple[etree._Element, ...]

    def placeholder_overridden(self, shape: etree._Element) -> bool:
        placeholder = shape.find("./p:nvPicPr/p:nvPr/p:ph", NS)
        if placeholder is None:
            return False
        for descendant in self.descendants:
            for other in descendant.findall(".//p:nvPr/p:ph", NS):
                # Slides match layout placeholders by idx; layouts match master
                # placeholders by type. Numeric shape IDs are part-local only.
                key = "type" if self.kind == "master" else "idx"
                default = "obj" if key == "type" else "0"
                if placeholder.get(key, default) == other.get(key, default):
                    return True
        return False


def inherited_picture_layers(
    package: ZipFile, slide_part: str, slide: etree._Element,
) -> tuple[PictureLayer, ...]:
    def related(part: str, suffix: str) -> tuple[str, etree._Element] | None:
        targets = [target for target, kind in _relationship_map(package, part).values()
                   if kind.endswith(suffix)]
        if not targets:
            return None
        if len(targets) != 1 or targets[0] not in package.namelist():
            raise SourceContentError(MANIFEST_INVALID, detail={
                "reason": "picture_ancestor_relationship_invalid", "part": part,
            })
        return targets[0], secure_xml(package.read(targets[0]), part_name=targets[0])

    layout = related(slide_part, "/slideLayout")
    if layout is None:
        return ()
    layout_part, layout_root = layout
    slide_hidden = not xml_true(slide.get("showMasterSp", "true"))
    layers = []
    master = related(layout_part, "/slideMaster")
    if master is not None:
        master_part, master_root = master
        suppression = ("slide_show_master_shapes_false" if slide_hidden else
                       "layout_show_master_shapes_false"
                       if not xml_true(layout_root.get("showMasterSp", "true")) else None)
        layers.append(PictureLayer(master_part, "master", master_root, suppression,
                                   (layout_root, slide)))
    layers.append(PictureLayer(layout_part, "layout", layout_root,
                               "slide_show_master_shapes_false" if slide_hidden else None,
                               (slide,)))
    return tuple(layers)
