"""Admission-frozen supplemental fonts; never mutate the registered frame/package."""
from __future__ import annotations

from fontTools.ttLib import TTFont, TTLibError

from models.svg_template_frame import SvgTemplateFontManifest
from services.svg_templates.frame_fonts import (
    MAX_FONT_BYTES, _installed_font_paths, artifact_digest, build_font_manifest,
    bundled_font_assets, font_asset_from_bytes, font_asset_for, font_validation_scope,
    resolve_font_manifest, font_codepoints,
)

KEY = "template_glyph_fallback"
VERSION = "svg-template-glyph-fallback/v1"


def coverage(asset):
    return font_codepoints(asset)


def _texts(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", by_alias=True)
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "text" and isinstance(item, str):
                yield item
            elif isinstance(item, (dict, list, tuple)):
                yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


def _candidates(missing):
    # Prefer packaged, verified faces, then the bounded installed-font inventory.
    yield from sorted(bundled_font_assets(), key=lambda a: (a.weight != 400, a.weight, a.digest))
    for path in _installed_font_paths():
        try:
            if not 0 < path.stat().st_size <= MAX_FONT_BYTES:
                continue
            with TTFont(str(path), lazy=True) as font:
                if ("fvar" in font or not missing.intersection(font.getBestCmap() or {})
                        or int(font["OS/2"].usWeightClass) not in {400, 700}):
                    continue
            asset = font_asset_from_bytes(path.read_bytes())
            # Export has stricter physical-face requirements than browser CSS.
            from services.svg_templates.font_admission import validate_template_export_fonts
            validate_template_export_fonts(build_font_manifest((asset,)))
            yield asset
        except (OSError, TTLibError, KeyError, ValueError):
            continue


def checked_superset(primary, effective):
    primary = SvgTemplateFontManifest.model_validate(primary)
    effective = SvgTemplateFontManifest.model_validate(effective)
    resolve_font_manifest(primary)
    resolve_font_manifest(effective)
    originals = {a.asset_id: a for a in primary.assets}
    assets = {a.asset_id: a for a in effective.assets}
    if (len(assets) != len(effective.assets) or len(originals) != len(primary.assets)
            or any(assets.get(key) != asset for key, asset in originals.items())):
        raise ValueError("svg_template_fallback_primary_changed")
    faces = {}
    for asset in effective.assets:
        for name in (asset.family, *asset.family_aliases):
            key = name.casefold(), asset.weight
            if key in faces and faces[key] != asset.digest:
                raise ValueError("svg_template_font_face_conflict")
            faces[key] = asset.digest
    if sum(len(data) for _, data in resolve_font_manifest(effective)) > MAX_FONT_BYTES:
        raise ValueError("svg_template_font_manifest_bytes_exceeded")
    return effective


@font_validation_scope()
def bind_source_glyph_fallback(snapshot, source_manifest):
    """New admissions only. Freeze needed eligible bytes, never discover on replay."""
    from services.svg_templates.selection_material import template_package
    selection = snapshot["svg_template"]
    primary = SvgTemplateFontManifest.model_validate(template_package(selection)["font_manifest"])
    resolve_font_manifest(primary)
    chars = {ord(c) for text in _texts(source_manifest) for c in text if not c.isspace()}
    missing = set().union(*(chars - coverage(asset) for asset in primary.assets))
    if not missing:
        return
    added = []
    remaining = set(missing)
    # Existing template faces are preferred over supplemental bytes.
    for asset in primary.assets:
        remaining.difference_update(coverage(asset))
    for asset in _candidates(remaining) if remaining else ():
        covered = remaining.intersection(coverage(asset))
        if not covered:
            continue
        try:
            combined = checked_superset(primary, build_font_manifest((*primary.assets, *added, asset)))
            from services.svg_templates.font_admission import validate_template_export_fonts
            validate_template_export_fonts(combined)
        except ValueError:
            continue
        added.append(asset)
        remaining.difference_update(covered)
        if not remaining:
            break
    if remaining:
        raise ValueError("svg_template_font_glyph_missing")
    supplemental = build_font_manifest(tuple(added)).model_dump(mode="json")
    binding = {"version": VERSION, "template_pin": selection["template_pin"],
               "base_manifest_digest": primary.digest, "manifest": supplemental}
    snapshot[KEY] = {**binding, "digest": artifact_digest(binding)}


@font_validation_scope()
def effective_template_font_manifest(snapshot):
    from services.svg_templates.generation import template_selection
    from services.svg_templates.selection_material import template_package
    selection = template_selection(snapshot)
    primary = template_package(selection)["font_manifest"]
    binding = snapshot.get(KEY)
    if binding is None:
        return primary
    if (not isinstance(binding, dict)
            or set(binding) != {"version", "template_pin", "base_manifest_digest", "manifest", "digest"}
            or binding["version"] != VERSION or binding["template_pin"] != selection["template_pin"]
            or binding["base_manifest_digest"] != primary["digest"]
            or binding["digest"] != artifact_digest({k: v for k, v in binding.items() if k != "digest"})):
        raise ValueError("svg_template_fallback_binding_mismatch")
    base = SvgTemplateFontManifest.model_validate(primary)
    extra = SvgTemplateFontManifest.model_validate(binding["manifest"])
    resolve_font_manifest(extra)
    combined = build_font_manifest((*base.assets, *extra.assets), required_families=base.required_families)
    return checked_superset(base, combined).model_dump(mode="json")


@font_validation_scope()
def materialize_body_fallbacks(root, primary, effective):
    """Split only uncovered characters, preserving text, positions and existing nodes."""
    manifest = checked_superset(primary, effective)
    cmaps = {asset.digest: coverage(asset) for asset in manifest.assets}
    originals = {asset.digest for asset in SvgTemplateFontManifest.model_validate(primary).assets}

    def pieces(value, asset, parent):
        if not value:
            return value, []
        prefix, spans = None, []
        candidates = sorted(manifest.assets, key=lambda a: (
            a.digest not in originals, abs(a.weight - asset.weight), a.family.casefold(), a.digest))
        last = None
        for char in value:
            chosen = asset if char.isspace() or ord(char) in cmaps[asset.digest] else next(
                (a for a in candidates if ord(char) in cmaps[a.digest]), None)
            if chosen is None:
                raise ValueError("svg_template_font_glyph_missing")
            if chosen == asset:
                if spans:
                    spans[-1].tail = (spans[-1].tail or "") + char
                else:
                    prefix = (prefix or "") + char
                last = None
            elif last == chosen.digest:
                spans[-1].text += char
            else:
                span = parent.makeelement("{http://www.w3.org/2000/svg}tspan", {
                    "font-family": chosen.family, "font-weight": str(chosen.weight)})
                span.text = char
                spans.append(span)
                last = chosen.digest
        return prefix, spans

    def visit(node, family=None, weight="400"):
        inherited_family, inherited_weight = family, weight
        style = dict(part.split(":", 1) for part in node.get("style", "").split(";") if ":" in part)
        style = {k.strip(): v.strip() for k, v in style.items()}
        family = style.get("font-family", node.get("font-family", family))
        weight = style.get("font-weight", node.get("font-weight", weight))
        weight = {"normal": "400", "bold": "700"}.get(str(weight), weight)
        children = list(node)
        if node.tag.rsplit("}", 1)[-1] in {"text", "tspan"}:
            asset = font_asset_for(manifest, (family or "").strip("'\""), int(weight))
            if asset.digest not in originals:
                parent_asset = font_asset_for(manifest, (inherited_family or "").strip("'\""), int(inherited_weight))
                if (node.tag.rsplit("}", 1)[-1] != "tspan" or children
                        or parent_asset.digest not in originals
                        or any(c.isspace() or ord(c) in cmaps[parent_asset.digest] for c in node.text or "")):
                    raise ValueError("svg_template_fallback_covered_text_changed")
            original = "".join(node.itertext())
            node.text, rebuilt = pieces(node.text, asset, node)
            for child in children:
                tail = child.tail
                visit(child, family, weight)
                child.tail, tails = pieces(tail, asset, node)
                rebuilt.extend((child, *tails))
            node[:] = rebuilt
            if "".join(node.itertext()) != original:
                raise ValueError("svg_template_fallback_text_changed")
        else:
            for child in children:
                visit(child, family, weight)
    visit(root)
