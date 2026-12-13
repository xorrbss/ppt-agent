"""Picture inheritance, explicit visibility and immutable source bindings."""

from collections import Counter
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Inches
import pytest

from services.source_content.digests import digest_bytes, digest_json
from services.source_content.pptx import extract_pptx_source_content


def _fixture(tmp_path):
    image = BytesIO()
    Image.new("RGB", (32, 24), "blue").save(image, format="PNG")
    image.seek(0)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text = "Source content"
    local = slide.shapes.add_picture(image, Inches(2), Inches(3), Inches(2), Inches(1))
    image_part = slide.part.related_part(local._element.blipFill.blip.get(qn("r:embed")))
    layout, master = slide.slide_layout, slide.slide_layout.slide_master
    pictures = {"slide": local._element}
    for kind, part in (("layout", layout.part), ("master", master.part)):
        picture = deepcopy(local._element)
        picture.blipFill.blip.set(qn("r:embed"), part.relate_to(image_part, RT.IMAGE))
        part._element.find(qn("p:cSld")).find(qn("p:spTree")).append(picture)
        pictures[kind] = picture
    return deck, slide, layout, master, pictures


def _extract(deck, tmp_path):
    path = tmp_path / "inherited.pptx"
    deck.save(path)
    return extract_pptx_source_content(path, owner_id="owner", reference_snapshot_id="reference")


def _pictures(result):
    return [block for block in result.manifest.units[0].blocks if block.kind == "image"]


def test_part_local_relationships_ids_z_order_and_receipt_binding(tmp_path):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    result = _extract(deck, tmp_path)
    blocks = _pictures(result)
    assert [b.payload["sourceLayer"] for b in blocks] == ["master", "layout", "slide"]
    assert len({b.source_block_id for b in blocks}) == 3
    assert len({b.payload["shapeId"] for b in blocks}) == 1
    assert len({b.payload["assetId"] for b in blocks}) == 1
    assert result.manifest.counts.image_occurrences == 3
    assert result.manifest.counts.unique_images == 1
    assert [b.payload["occurrence"] for b in blocks] == [1, 2, 3]
    assert [b.payload["sourceZOrder"]["layer"] for b in blocks] == [0, 1, 2]
    assert blocks[0].order < blocks[1].order < blocks[2].order
    for block in blocks:
        assert block.payload["geometry"]["source"] == block.payload["sourceLayer"]
        assert block.content_digest == digest_json(block.payload)
        assert block.payload["retentionPolicy"] == "preserve_source_picture"
        assert block.payload["visibility"]["occlusion"] == "not_evaluated"
    from services.svg_source_layout import source_pages
    from services.generation_core.authoring.author_source_svg_layout import whole_page_view_facts
    pages = source_pages(result.manifest)
    facts = [fact for fact in whole_page_view_facts(pages[0]) if fact["kind"] == "image"]
    assert {f["source_id"] for f in facts} == {b.source_block_id for b in blocks}
    assert all(f["data"]["sourcePart"] for f in facts)


@pytest.mark.parametrize("target,value,expected", [
    ("slide", "0", ["slide"]), ("slide", "false", ["slide"]),
    ("layout", "false", ["layout", "slide"]),
    ("layout", "true", ["master", "layout", "slide"]),
])
def test_show_master_shapes_is_auditable(tmp_path, target, value, expected):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    {"slide": slide, "layout": layout}[target]._element.set("showMasterSp", value)
    result = _extract(deck, tmp_path)
    assert [b.payload["sourceLayer"] for b in _pictures(result)] == expected
    suppressed = [o for o in result.manifest.inventory_objects
                  if o.classification.startswith("suppressed_picture:")]
    assert len(suppressed) == 3 - len(expected)
    assert all(not o.content_bearing and o.supported and o.target_part for o in suppressed)


@pytest.mark.parametrize("hidden", [False, True])
def test_group_placement_and_hidden_ancestor(tmp_path, hidden):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    group = parse_xml(
        '<p:grpSp %s><p:nvGrpSpPr><p:cNvPr id="40" name="group" hidden="%s"/>'
        '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>'
        '<a:off x="100" y="200"/><a:ext cx="2000" cy="3000"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="1000" cy="1000"/>'
        '</a:xfrm></p:grpSpPr></p:grpSp>' % (nsdecls("p", "a"), str(hidden).lower()))
    tree = pictures["layout"].getparent()
    tree.append(group)
    group.append(pictures["layout"])
    result = _extract(deck, tmp_path)
    blocks = _pictures(result)
    assert len(blocks) == (2 if hidden else 3)
    if not hidden:
        block = next(b for b in blocks if b.payload["sourceLayer"] == "layout")
        assert block.payload["geometry"]["x"] == 100 + 2 * Inches(2)
        assert block.payload["geometry"]["y"] == 200 + 3 * Inches(3)
        assert block.payload["geometry"]["cx"] == 2 * Inches(2)
        assert block.payload["sourceParentTransform"] == [2, 0, 0, 3, 100, 200]
        assert len(block.payload["sourceZOrder"]["shapePath"]) == 2
    else:
        assert any(o.classification == "suppressed_picture:hidden_shape"
                   for o in result.manifest.inventory_objects)


def test_hidden_picture_and_placeholder_override(tmp_path):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    pictures["master"].nvPicPr.cNvPr.set("hidden", "true")
    for kind in ("layout", "slide"):
        pictures[kind].nvPicPr.nvPr.append(parse_xml('<p:ph %s type="pic" idx="8"/>' % nsdecls("p")))
    result = _extract(deck, tmp_path)
    assert [b.payload["sourceLayer"] for b in _pictures(result)] == ["slide"]
    classes = {o.classification for o in result.manifest.inventory_objects}
    assert "suppressed_picture:hidden_shape" in classes
    assert "suppressed_picture:overridden_picture_placeholder" in classes


def test_uncertain_placeholder_is_preserved_with_explicit_ambiguity(tmp_path):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    pictures["layout"].nvPicPr.nvPr.append(parse_xml('<p:ph %s type="pic" idx="8"/>' % nsdecls("p")))
    result = _extract(deck, tmp_path)
    block = next(b for b in _pictures(result) if b.payload["sourceLayer"] == "layout")
    assert block.payload["inheritanceAmbiguity"] == "uninstantiated_picture_placeholder"
    assert block.payload["visualMeaning"] == "unclassified"


@pytest.mark.parametrize("amount,alpha,state", [
    (None, 255, "opaque"), ("0", 0, "fully_transparent"),
    ("50000", 128, "partially_transparent"), ("50%", 128, "partially_transparent"),
    ("200000", 255, "opaque"),
])
def test_inherited_opacity_is_baked_and_retained(tmp_path, amount, alpha, state):
    deck, slide, layout, master, pictures = _fixture(tmp_path)
    attribute = '' if amount is None else f' amt="{amount}"'
    pictures["layout"].blipFill.blip.append(parse_xml(
        '<a:alphaModFix %s%s/>' % (nsdecls("a"), attribute)))
    result = _extract(deck, tmp_path)
    blocks = _pictures(result)
    assert len(blocks) == 3  # Even fully transparent artwork is not discarded.
    block = next(b for b in blocks if b.payload["sourceLayer"] == "layout")
    assert block.payload["rasterAlpha"] == {"state": state, "minimum": alpha, "maximum": alpha}
    assert block.payload["colorTransforms"] == []
    assert block.payload["colorTransformedFrom"]["colorTransforms"][0]["kind"] == "alphaModFix"
    assert block.content_digest == digest_json(block.payload)
    asset = next(a for a in result.assets if a.asset_id == block.payload["assetId"])
    with Image.open(BytesIO(asset.payload)) as image:
        assert image.getpixel((0, 0)) == (0, 0, 255, alpha)


def test_alpha_modulation_keeps_effect_order_and_existing_alpha():
    from services.source_content.pptx_image_effects import bake_image_effects

    source = BytesIO()
    Image.new("RGBA", (1, 1), (255, 0, 0, 128)).save(source, format="PNG")
    change = {"kind": "colorChange", "fromColor": "#FF0000", "fromAlpha": 128 / 255,
              "toColor": "#00FF00", "toAlpha": 1, "useAlpha": True}
    half = {"kind": "alphaModFix", "amount": 0.5}
    triple = {"kind": "alphaModFix", "amount": 3}
    for effects, expected in [
        ([change, half], (0, 255, 0, 128)),
        ([half, change], (255, 0, 0, 64)),
        ([triple, half], (255, 0, 0, 128)),
        ([half, triple], (255, 0, 0, 192)),
    ]:
        with Image.open(BytesIO(bake_image_effects(source.getvalue(), effects))) as image:
            assert image.getpixel((0, 0)) == expected
    # A mixed chain must not partially bake alpha then leave the rest behind.
    assert bake_image_effects(source.getvalue(), [half, {"kind": "unsupported"}]) is None


@pytest.mark.parametrize("amount", ["-1", "NaN%", "broken"])
def test_invalid_opacity_is_not_silently_admitted(tmp_path, amount):
    from services.source_content.errors import SourceContentError

    deck, slide, layout, master, pictures = _fixture(tmp_path)
    pictures["layout"].blipFill.blip.append(parse_xml(
        '<a:alphaModFix %s amt="%s"/>' % (nsdecls("a"), amount)))
    with pytest.raises(SourceContentError):
        _extract(deck, tmp_path)


def test_actual_deck_inherited_occurrences(tmp_path):
    """Opt-in local evidence check; no private deck or sample-specific production rule."""
    evidence_dir = os.environ.get("PPTX_INHERITANCE_EVIDENCE_DIR")
    if not evidence_dir:
        pytest.skip("Private extraction evidence was not supplied")
    directory = Path(evidence_dir)
    plan = json.loads((directory / "d-verification-plan.json").read_text(encoding="utf-8-sig"))
    inventory = json.loads((directory / "ax-inherited-image-inventory.json").read_text(encoding="utf-8-sig"))
    result = extract_pptx_source_content(Path(plan["approved_actual_source"]),
        owner_id="inheritance-verification", reference_snapshot_id="actual-source")
    baseline = json.loads((directory / "ax-admitted-source-manifest.json").read_text(encoding="utf-8-sig"))
    assert result.manifest.source_digest == baseline["sourceDigest"]
    previous_blocks = {block["sourceBlockId"]: block for page in baseline["units"] for block in page["blocks"]}
    current_blocks = {block.source_block_id: block for page in result.manifest.units for block in page.blocks}
    assert previous_blocks.keys() <= current_blocks.keys()
    for block_id, previous in previous_blocks.items():
        current = current_blocks[block_id]
        if previous["kind"] != "image":
            assert current.payload == previous["payload"]
        else:
            # Provenance and occurrence counters are additive/resequenced; the
            # original local picture's actual asset and placement stay intact.
            for key in ("assetId", "contentDigest", "geometry", "crop", "colorTransforms"):
                assert current.payload[key] == previous["payload"][key]
    expected = Counter((page["page"], layer["kind"], image["part"])
        for page in inventory["pages"] for layer in page["layers"]
        if layer["kind"] != "slide" for image in layer["images"] if image["location"] == "picture")
    inherited = [(page.source_index + 1, block) for page in result.manifest.units
                 for block in page.blocks if block.kind == "image" and block.payload.get("inherited")]
    observed = Counter((page, block.payload["sourceLayer"], block.payload["sourceMediaPart"])
                       for page, block in inherited)
    assert observed == expected
    assert result.manifest.counts.image_occurrences == baseline["counts"]["imageOccurrences"] + len(inherited)
    assert len(result.manifest.units) == inventory["page_count"]
    assets = {asset.asset_id: asset for asset in result.assets}
    for page, block in inherited:
        assert block.payload["contentDigest"] == digest_bytes(assets[block.payload["assetId"]].payload)
        assert block.content_digest == digest_json(block.payload)
        assert all(block.payload["geometry"].get(key) is not None for key in ("x", "y", "cx", "cy"))
    ids = [block.source_block_id for page in result.manifest.units for block in page.blocks]
    assert len(ids) == len(set(ids))
    report = {"source_units": len(result.manifest.units), "inherited_occurrences": len(inherited),
        "inherited_assets": len({block.payload["assetId"] for _, block in inherited}),
        "inherited_media_parts": len({block.payload["sourceMediaPart"] for _, block in inherited}),
        "inherited_alpha_states": dict(Counter(block.payload["rasterAlpha"]["state"] for _, block in inherited)),
        "inherited_effect_chains": [
            {"source_block_id": block.source_block_id, "source_media_part": block.payload["sourceMediaPart"],
             "original": block.payload["colorTransformedFrom"], "raster_alpha": block.payload["rasterAlpha"]}
            for _, block in inherited if "colorTransformedFrom" in block.payload],
        "counts": result.manifest.counts.model_dump(mode="json", by_alias=True),
        "manifest_id": result.manifest.manifest_id, "manifest_digest": result.manifest.manifest_digest,
        "previous_source_blocks_preserved": len(previous_blocks),
        "by_page": [{"page": page.source_index + 1, "inherited_pictures": sum(
            block.kind == "image" and block.payload.get("inherited", False) for block in page.blocks)}
            for page in result.manifest.units],
        "limitations": ["Extraction only; no runtime, rendering or Office export was executed.",
                        "Meaning and occlusion are not inferred; visible inherited art stays source content."]}
    (directory / "inherited-picture-extraction-check.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
