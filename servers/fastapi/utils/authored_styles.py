"""File-backed style presets for the authored presentation mode.

Style briefs are intentionally kept server-side.  The public catalogue only exposes
the display metadata required by a picker, so clients cannot accidentally treat a
brief as an editable prompt contract.
"""

from __future__ import annotations

import copy
import hashlib
import io
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from PIL import Image, UnidentifiedImageError
import yaml

from utils.env_settings.authored_runtime import (
    get_authored_exact_reconstruction_settings,
)

# Re-exported: the loader lives apart only because this file is past the ratchet.
from utils.authored_style_exemplars import load_style_exemplar  # noqa: F401
from utils.authored_style_svg_recovery import load_style_recovery_candidates, is_private_recovery_asset
from utils.authored_style_catalogue import canonical_authored_style_id
from models.canvas_defaults import DEFAULT_CANVAS_SIZE_PX
from utils.hashing import sha256_hex


LOGGER = logging.getLogger(__name__)
DEFAULT_AUTHORED_STYLE_ID = "default"
AUTHORED_STYLES_DIRECTORY = Path(__file__).resolve().parent.parent / "authored_styles"
AUTHORED_STYLE_ASSETS_DIRECTORY = Path(__file__).resolve().parent.parent / "authored_style_assets"
DEFAULT_AUTHORED_STYLE_CATEGORY = "general"
AUTHORED_STYLE_CATEGORIES = frozenset({"general", "business", "technology", "research", "editorial", "creative"})
#: Vendored icon family (``assets/icon_families/<id>``) a style's figure icons
#: are picked from when its YAML names none. Business decks get Tabler's
#: outline set, which is the more specific of the two for documents, public
#: sector, finance and infrastructure labels; every other category Lucide.
DEFAULT_ICON_FAMILY = "lucide"
DEFAULT_ICON_FAMILY_BY_CATEGORY = {"business": "tabler-outline"}
_ENGLISH_IDENTIFIER_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_HEX_COLOR_PATTERN = re.compile(r"^#[0-9A-Fa-f]{6}$")
_REFERENCE_ROLES = frozenset(
    {
        "cover",
        "content",
        "data",
        "timeline",
        "architecture",
        "closing",
        "section",
        "agenda",
    }
)

#: Where a role looks for its references, in order, until a style supplies some.
#: The two roles the chapter plan inserts are new, so no existing style has an
#: image for them; falling back keeps those decks on the style they chose rather
#: than authoring their divider and agenda pages against no reference at all.
#: A divider is composed like a cover — an announcement on a full field — and an
#: agenda is composed like a content page, which is what those fallbacks say.
_REFERENCE_ROLE_FALLBACKS: Mapping[str, tuple[str, ...]] = {
    "section": ("section", "cover"),
    "agenda": ("agenda", "content"),
}
_REFERENCE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MAX_REFERENCES_PER_ROLE = 2
_STYLE_REFERENCE = "style_reference"
_EXACT_RECONSTRUCTION = "exact_reconstruction"
_REFERENCE_MODES = frozenset({_STYLE_REFERENCE, _EXACT_RECONSTRUCTION})
_EXACT_SOURCE_SIZE = DEFAULT_CANVAS_SIZE_PX


class AuthoredExactReconstructionUnavailableError(ValueError):
    """An exact preset was requested but is not safe to expose or execute."""


def _configured_exact_style_ids() -> frozenset[str]:
    configured = get_authored_exact_reconstruction_settings()
    return frozenset(
        item
        for item in configured.style_ids
        if _ENGLISH_IDENTIFIER_PATTERN.fullmatch(item)
    )


def exact_reconstruction_is_allowed(style_id: str) -> bool:
    """Return whether a private exact preset passes both rollout controls."""
    configured = get_authored_exact_reconstruction_settings()
    return configured.enabled and style_id in _configured_exact_style_ids()


@dataclass(frozen=True)
class AuthoredStyle:
    id: str
    name: str
    description: str
    preview_bg: str
    preview_accent: str
    brief: str
    category: str = DEFAULT_AUTHORED_STYLE_CATEGORY
    tags: list[str] = field(default_factory=list)
    use_cases: list[str] = field(default_factory=list)
    preview_palette: Optional[list[str]] = None
    preview_variant: Optional[str] = None
    preview_image: Optional[Path] = None
    primary_color: Optional[str] = None
    background_color: Optional[str] = None
    heading_font: Optional[str] = None
    body_font: Optional[str] = None
    mono_font: Optional[str] = None
    illustration_prompt: Optional[str] = None
    icon_family: str = DEFAULT_ICON_FAMILY
    reference_images: Mapping[str, tuple[Path, ...]] = field(default_factory=dict)
    # Ordered, private source-slide mapping for exact reconstruction.  Unlike the
    # role references above, these are zipped to deck positions one-to-one and are
    # intentionally omitted from ``public_dict``.
    slide_reference_images: tuple[Path, ...] = ()
    # Private preset opt-in: omitted/legacy YAML remains art-direction-only, and
    # public style-selection response shapes remain unchanged.
    reference_mode: str = _STYLE_REFERENCE
    # Private provenance used to re-check path containment at generation time.
    assets_root: Optional[Path] = None
    # Positional mapping is explicit even when scalar entries use list position.
    slide_reference_indices: tuple[int, ...] = ()
    composer_profile: Mapping[str, Any] | None = None
    svg_overrides: Mapping[str, Any] | None = None
    # Private, byte-bound full-page SVG material; never a role bitmap reference.
    validated_recovery_candidates: tuple[Mapping[str, Any], ...] = ()

    def public_dict(self) -> dict[str, Any]:
        """Return only the fields safe and useful for style selection clients."""
        preview: dict[str, Any] = {
            "bg": self.preview_bg,
            "accent": self.preview_accent,
        }
        if self.preview_palette is not None:
            preview["palette"] = list(self.preview_palette)
        if self.preview_variant is not None:
            preview["variant"] = self.preview_variant
        if self.preview_image is not None:
            preview["image"] = f"/api/v1/ppt/authored/styles/{self.id}/preview"

        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "tags": list(self.tags),
            "use_cases": list(self.use_cases),
            "preview": preview,
        }


_BUILTIN_DEFAULT_STYLE = AuthoredStyle(
    id=DEFAULT_AUTHORED_STYLE_ID,
    name="기본 블루프린트",
    description="깔끔한 흰 바탕과 브랜드 블루로 구성한 범용 프레젠테이션 스타일",
    preview_bg="#F8FAFC",
    preview_accent="#2563EB",
    brief=(
        "Use a clear consulting-style layout with generous whitespace, restrained blue "
        "accents, strong hierarchy, and simple editorial data treatments."
    ),
)


def _required_string(data: Mapping[str, Any], key: str, source: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source.name}: '{key}' must be a non-empty string")
    return value.strip()


def _color(data: Mapping[str, Any], key: str, source: Path) -> str:
    value = _required_string(data, key, source)
    if not _HEX_COLOR_PATTERN.fullmatch(value):
        raise ValueError(f"{source.name}: '{key}' must be a #RRGGBB color")
    return value


def _string_list(data: Mapping[str, Any], key: str, source: Path) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"{source.name}: '{key}' must be a list of strings")

    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{source.name}: '{key}[{index}]' must be a non-empty string")
        result.append(item.strip())
    return result


def _optional_color_list(data: Mapping[str, Any], key: str, source: Path) -> Optional[list[str]]:
    if key not in data:
        return None
    values = _string_list(data, key, source)
    for index, value in enumerate(values):
        if not _HEX_COLOR_PATTERN.fullmatch(value):
            raise ValueError(f"{source.name}: '{key}[{index}]' must be a #RRGGBB color")
    return values


def _optional_identifier(data: Mapping[str, Any], key: str, source: Path) -> Optional[str]:
    if key not in data:
        return None
    value = _required_string(data, key, source)
    if not _ENGLISH_IDENTIFIER_PATTERN.fullmatch(value):
        raise ValueError(f"{source.name}: '{key}' must be an English identifier")
    return value


def _optional_string(data: Mapping[str, Any], key: str, source: Path) -> Optional[str]:
    if key not in data:
        return None
    return _required_string(data, key, source)


def _reference_mode(data: Mapping[str, Any], source: Path) -> str:
    value = data.get("reference_mode", _STYLE_REFERENCE)
    normalized = value.strip().lower() if isinstance(value, str) else value
    if not isinstance(normalized, str) or normalized not in _REFERENCE_MODES:
        supported = ", ".join(sorted(_REFERENCE_MODES))
        raise ValueError(f"{source.name}: 'reference_mode' must be one of: {supported}")
    return normalized


def _optional_color(data: Mapping[str, Any], key: str, source: Path) -> Optional[str]:
    if key not in data:
        return None
    return _color(data, key, source)


def _asset_path(value: Any, source: Path, assets_directory: Path) -> Optional[Path]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source.name}: reference asset path must be a non-empty string")
    candidate = (assets_directory / value.strip()).resolve()
    root = assets_directory.resolve()
    if is_private_recovery_asset(assets_directory / value.strip(), assets_directory):
        raise ValueError(f"{source.name}: private recovery assets cannot be public style references")
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{source.name}: reference asset must stay inside {assets_directory.name}") from exc
    if candidate.suffix.lower() not in _REFERENCE_SUFFIXES:
        raise ValueError(f"{source.name}: unsupported reference asset type '{candidate.suffix}'")
    if not candidate.is_file():
        # Reference assets can belong to private exact-reconstruction presets.
        # Keep the local asset root/path out of process logs; the preset filename
        # is sufficient for an operator to locate and validate its manifest.
        LOGGER.warning("Missing authored style reference asset declared by %s", source.name)
        return None
    return candidate


def _reference_images(data: Mapping[str, Any], source: Path, assets_directory: Path) -> Mapping[str, tuple[Path, ...]]:
    raw = data.get("reference_images", {})
    if not isinstance(raw, Mapping):
        raise ValueError(f"{source.name}: 'reference_images' must be a mapping")
    result: dict[str, tuple[Path, ...]] = {}
    for role, values in raw.items():
        if role not in _REFERENCE_ROLES:
            raise ValueError(f"{source.name}: unsupported reference role '{role}'")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ValueError(f"{source.name}: reference_images.{role} must be a list")
        if len(values) > _MAX_REFERENCES_PER_ROLE:
            raise ValueError(
                f"{source.name}: reference_images.{role} accepts at most {_MAX_REFERENCES_PER_ROLE} images"
            )
        resolved = tuple(path for value in values if (path := _asset_path(value, source, assets_directory)) is not None)
        if resolved:
            result[str(role)] = resolved
    return result


def _slide_reference_images(
    data: Mapping[str, Any],
    source: Path,
    assets_directory: Path,
    *,
    strict: bool,
) -> tuple[tuple[Path, ...], tuple[int, ...]]:
    raw = data.get("slide_reference_images", [])
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError(f"{source.name}: 'slide_reference_images' must be a list")
    resolved: list[Path] = []
    indices: list[int] = []
    for index, value in enumerate(raw):
        if isinstance(value, Mapping):
            unknown = set(value) - {"slide_index", "source"}
            if unknown:
                raise ValueError(
                    f"{source.name}: slide_reference_images[{index}] has unsupported "
                    f"fields: {', '.join(sorted(str(item) for item in unknown))}"
                )
            declared_index = value.get("slide_index")
            if not isinstance(declared_index, int) or isinstance(declared_index, bool):
                raise ValueError(f"{source.name}: slide_reference_images[{index}].slide_index must be an integer")
            asset_value = value.get("source")
        else:
            # Scalar entries remain compatible; their stable key is the zero-based
            # list position and is rechecked against the outline before generation.
            declared_index = index
            asset_value = value
        if declared_index != index:
            raise ValueError(
                f"{source.name}: slide_reference_images must use contiguous stable "
                f"slide_index values; expected {index}, got {declared_index}"
            )
        path = _asset_path(asset_value, source, assets_directory)
        if path is None:
            if strict:
                raise ValueError(
                    f"{source.name}: slide_reference_images[{index}] is missing or "
                    "unreadable; exact source positions cannot be compacted"
                )
            continue
        resolved.append(path)
        indices.append(declared_index)
    return tuple(resolved), tuple(indices)


def _image_format_from_magic(payload: bytes) -> Optional[str]:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(payload) >= 12 and payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return "webp"
    return None


def _validate_exact_source_image(path: Path, source: Path) -> str:
    try:
        payload = path.read_bytes()
    except OSError:
        # This validation can run inside a background worker whose traceback is
        # logged. Suppress the filesystem exception chain so private asset paths
        # cannot escape through that traceback.
        raise ValueError(f"{source.name}: exact source image is not readable") from None
    detected = _image_format_from_magic(payload)
    if detected is None:
        raise ValueError(f"{source.name}: exact source must contain PNG, JPEG, or WebP magic bytes")
    suffix_format = "jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else path.suffix.lower()[1:]
    if suffix_format != detected:
        raise ValueError(f"{source.name}: exact source extension does not match its image bytes")
    try:
        with Image.open(BytesIO(payload)) as image:
            size = image.size
            image.verify()
    except (OSError, UnidentifiedImageError):
        raise ValueError(f"{source.name}: exact source image is corrupt") from None
    if size != _EXACT_SOURCE_SIZE:
        raise ValueError(f"{source.name}: exact source must be 1280x720 pixels, got {size[0]}x{size[1]}")
    return sha256_hex(payload)


def _validate_exact_sources(paths: Sequence[Path], source: Path, assets_directory: Path) -> tuple[str, ...]:
    root = assets_directory.resolve()
    resolved_paths: list[Path] = []
    digests: list[str] = []
    for path in paths:
        resolved = path.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            raise ValueError(f"{source.name}: exact source must stay inside {assets_directory.name}") from None
        resolved_paths.append(resolved)
        digests.append(_validate_exact_source_image(resolved, source))
    if len(set(resolved_paths)) != len(resolved_paths) or len(set(digests)) != len(digests):
        raise ValueError(
            f"{source.name}: exact reconstruction requires a unique source image "
            "per slide, including slides with the same role"
        )
    return tuple(digests)


#: The deck ROLE vocabulary mapped onto the keys a style brief uses for its own
#: SLIDE ARCHETYPES section and its reference images. Unbridged in the prompt, a
#: PROBLEM/PILLARS/OUTCOMES page was authored against no archetype at all.
_ROLE_ARCHETYPES: Mapping[str, str] = {
    "COVER": "cover",
    "CLOSING": "closing",
    "SECTION": "section",
    "AGENDA": "agenda",
    "ROADMAP": "timeline",
    "TIMELINE": "timeline",
    "OUTCOMES": "data",
    "METRICS": "data",
    "DATA": "data",
    "ARCHITECTURE": "architecture",
    "SYSTEM": "architecture",
    "SOLUTION": "architecture",
}


def archetype_for_role(role: str) -> str:
    """The style-brief archetype a deck role composes against."""
    return _ROLE_ARCHETYPES.get((role or "").strip().upper(), "content")


def reference_images_for_role(style: Optional[AuthoredStyle], role: str) -> tuple[Path, ...]:
    """Return the small, role-appropriate reference set for one authored slide."""
    if style is None:
        return ()
    key = archetype_for_role(role)
    references = getattr(style, "reference_images", {})
    for candidate in _REFERENCE_ROLE_FALLBACKS.get(key, (key,)):
        resolved = references.get(candidate, ())
        if resolved:
            return tuple(resolved)
    return ()


def _read_style_mapping(source: Path) -> Mapping[str, Any]:
    return _style_mapping_from_bytes(source.read_bytes(), source)


def _style_mapping_from_bytes(raw: bytes, source: Path) -> Mapping[str, Any]:
    # Decoded exactly as ``source.open("r", encoding="utf-8")`` would decode the
    # file (strict UTF-8, universal newlines), so cached bytes parse the same.
    with io.TextIOWrapper(BytesIO(raw), encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, Mapping):
        raise ValueError(f"{source.name}: style must be a mapping")
    return data


def _declared_exact_style_id(data: Mapping[str, Any]) -> Optional[str]:
    style_id = data.get("id")
    reference_mode = data.get("reference_mode", _STYLE_REFERENCE)
    if not isinstance(style_id, str) or not isinstance(reference_mode, str):
        return None
    if reference_mode.strip().lower() != _EXACT_RECONSTRUCTION:
        return None
    return style_id.strip() or None


def _parse_style(
    source: Path,
    assets_directory: Path,
    data: Optional[Mapping[str, Any]] = None,
) -> AuthoredStyle:
    data = data if data is not None else _read_style_mapping(source)

    preview = data.get("preview")
    if not isinstance(preview, Mapping):
        raise ValueError(f"{source.name}: 'preview' must be a mapping")

    category = data.get("category", DEFAULT_AUTHORED_STYLE_CATEGORY)
    if not isinstance(category, str) or category not in AUTHORED_STYLE_CATEGORIES:
        supported = ", ".join(sorted(AUTHORED_STYLE_CATEGORIES))
        raise ValueError(f"{source.name}: 'category' must be one of: {supported}")

    tokens = data.get("design_tokens", {})
    if not isinstance(tokens, Mapping):
        raise ValueError(f"{source.name}: 'design_tokens' must be a mapping")

    illustration = data.get("illustration", {})
    if not isinstance(illustration, Mapping):
        raise ValueError(f"{source.name}: 'illustration' must be a mapping")

    icon_family = data.get("icon_family", DEFAULT_ICON_FAMILY_BY_CATEGORY.get(category, DEFAULT_ICON_FAMILY))
    if not isinstance(icon_family, str) or not _ENGLISH_IDENTIFIER_PATTERN.fullmatch(icon_family):
        raise ValueError(f"{source.name}: 'icon_family' must be a lowercase identifier")

    preview_image = None
    if "image" in preview:
        preview_image = _asset_path(preview["image"], source, assets_directory)

    reference_images = _reference_images(data, source, assets_directory)
    composer_profile = data.get("composer_profile")
    svg_overrides = data.get("svg_overrides")
    if svg_overrides is not None:
        if not isinstance(svg_overrides, Mapping) or set(svg_overrides) - {
            "layout_hints",
            "common_guidance",
            "resolved_sections",
        }:
            raise ValueError(f"{source.name}: invalid svg_overrides")
        for key, value in svg_overrides.items():
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{source.name}: svg_overrides.{key} must be a string list")
    if composer_profile is not None:
        from utils.authored_style_chrome import StyleChromeProfile

        composer_profile = StyleChromeProfile.model_validate(composer_profile).model_dump(mode="json")
    reference_mode = _reference_mode(data, source)
    slide_reference_images, slide_reference_indices = _slide_reference_images(
        data,
        source,
        assets_directory,
        strict=reference_mode == "exact_reconstruction",
    )
    if reference_mode == "exact_reconstruction" and not slide_reference_images:
        raise ValueError(f"{source.name}: exact_reconstruction requires readable slide_reference_images")
    if reference_mode == _EXACT_RECONSTRUCTION:
        _validate_exact_sources(slide_reference_images, source, assets_directory)

    return AuthoredStyle(
        id=_required_string(data, "id", source),
        name=_required_string(data, "name", source),
        description=_required_string(data, "description", source),
        preview_bg=_color(preview, "bg", source),
        preview_accent=_color(preview, "accent", source),
        brief=_required_string(data, "brief", source),
        category=category,
        icon_family=icon_family,
        tags=_string_list(data, "tags", source),
        use_cases=_string_list(data, "use_cases", source),
        preview_palette=_optional_color_list(preview, "palette", source),
        preview_variant=_optional_identifier(preview, "variant", source),
        preview_image=preview_image,
        primary_color=_optional_color(tokens, "primary", source),
        background_color=_optional_color(tokens, "background", source),
        heading_font=_optional_string(tokens, "heading_font", source),
        body_font=_optional_string(tokens, "body_font", source),
        mono_font=_optional_string(tokens, "mono_font", source),
        illustration_prompt=_optional_string(illustration, "style_prompt", source),
        reference_images=reference_images,
        slide_reference_images=slide_reference_images,
        reference_mode=reference_mode,
        assets_root=assets_directory.resolve(),
        slide_reference_indices=slide_reference_indices,
        composer_profile=composer_profile,
        svg_overrides=svg_overrides,
        validated_recovery_candidates=load_style_recovery_candidates(
            data, source, assets_directory, _required_string(data, "id", source),
        ),
    )


def validate_exact_reconstruction_style(
    style: AuthoredStyle,
    *,
    slide_count: int,
    roles: Sequence[str],
) -> None:
    """Fail closed before generation unless an exact preset is fully mapped.

    The authored outline has no persistent slide identifier, so the stable mapping
    contract is the zero-based outline position recorded by
    ``slide_reference_indices``.  Loaded presets retain their private assets root
    so containment and image bytes can be rechecked immediately before authoring.
    """
    if getattr(style, "reference_mode", _STYLE_REFERENCE) != _EXACT_RECONSTRUCTION:
        return
    if not exact_reconstruction_is_allowed(style.id):
        raise AuthoredExactReconstructionUnavailableError(
            f"Exact reconstruction style '{style.id}' is disabled or not allow-listed"
        )
    if slide_count < 1 or len(roles) != slide_count:
        raise ValueError(f"Exact reconstruction style '{style.id}' requires one role per slide")

    paths = tuple(getattr(style, "slide_reference_images", ()))
    indices = tuple(getattr(style, "slide_reference_indices", ()))
    expected_indices = tuple(range(slide_count))
    if len(paths) != slide_count or indices != expected_indices:
        raise ValueError(
            f"Exact reconstruction style '{style.id}' requires exactly {slide_count} "
            "source images mapped to contiguous zero-based slide indices"
        )

    assets_root = getattr(style, "assets_root", None)
    if not isinstance(assets_root, Path):
        raise ValueError(f"Exact reconstruction style '{style.id}' has no validated assets root")
    source = Path(f"{style.id}.yaml")
    digests = _validate_exact_sources(paths, source, assets_root)

    seen_by_role: dict[str, set[tuple[Path, str]]] = {}
    for role, path, digest in zip(roles, paths, digests):
        normalized_role = (role or "CONTENT").strip().upper()
        identity = (path.resolve(), digest)
        if identity in seen_by_role.setdefault(normalized_role, set()):
            raise ValueError(
                f"Exact reconstruction style '{style.id}' reuses a source for multiple {normalized_role} slides"
            )
        seen_by_role[normalized_role].add(identity)


#: A catalogue snapshot is stored only when every file it read is at least this
#: much older than the moment it was read.  A file written inside the window
#: could be rewritten within the same filesystem timestamp tick, so such a
#: snapshot is used once and not stored (git's "racily clean" rule).
_CATALOGUE_SETTLE_NS = 2_000_000_000
_CATALOGUE_CACHE_LIMIT = 8


class _SourceOutcome:
    """One style file's read and parse result, computed at most once per snapshot."""

    __slots__ = ("raw", "read_error", "_data", "_data_error", "_data_done",
                 "_style", "_style_error", "_style_done", "_lock")

    def __init__(self, raw: Optional[bytes], read_error: Optional[OSError]) -> None:
        self.raw = raw
        self.read_error = read_error
        self._data: Optional[Mapping[str, Any]] = None
        self._data_error: Optional[BaseException] = None
        self._data_done = False
        self._style: Optional[AuthoredStyle] = None
        self._style_error: Optional[BaseException] = None
        self._style_done = False
        self._lock = threading.Lock()

    def mapping(self, source: Path) -> Mapping[str, Any]:
        """Same result or exception as ``_read_style_mapping(source)``.

        The mapping is shared by the snapshot and must be treated as read-only.
        """
        if self.read_error is not None:
            raise self.read_error.with_traceback(None)
        with self._lock:
            if not self._data_done:
                try:
                    self._data = _style_mapping_from_bytes(self.raw or b"", source)
                except (ValueError, yaml.YAMLError) as exc:
                    self._data_error = exc
                self._data_done = True
        if self._data_error is not None:
            raise self._data_error.with_traceback(None)
        assert self._data is not None
        return self._data

    def style(self, source: Path, assets_directory: Path, data: Mapping[str, Any]) -> AuthoredStyle:
        """Same result or exception as ``_parse_style(source, assets_directory, data)``.

        The parsed instance stays private to the snapshot; callers get a deep copy,
        exactly as independent as the object an uncached parse returned.
        """
        with self._lock:
            if not self._style_done:
                try:
                    self._style = _parse_style(source, assets_directory, data)
                except (ValueError, OSError, yaml.YAMLError) as exc:
                    self._style_error = exc
                self._style_done = True
        if self._style_error is not None:
            raise self._style_error.with_traceback(None)
        assert self._style is not None
        return copy.deepcopy(self._style)


@dataclass(frozen=True)
class _CatalogueSnapshot:
    fingerprint: Optional[tuple]
    sources: tuple[Path, ...]
    outcomes: Mapping[Path, _SourceOutcome]


_CATALOGUE_CACHE: dict[tuple[str, str], _CatalogueSnapshot] = {}
_CATALOGUE_CACHE_LOCK = threading.Lock()


def _assets_fingerprint(assets_directory: Path, newest: list[int]) -> Optional[tuple]:
    """Stat every file under the assets root; ``None`` when it cannot be listed.

    Style parsing reads, or checks the existence of, files under this root only
    (references and recovery material must resolve inside it), so an added,
    removed, resized or rewritten asset changes the fingerprint.
    """
    entries: list[tuple[str, int, int]] = []
    pending = [assets_directory]
    try:
        if not assets_directory.exists():
            return ("missing",)
        while pending:
            current = pending.pop()
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                        continue
                    stat = entry.stat()
                    newest[0] = max(newest[0], stat.st_mtime_ns)
                    entries.append((entry.path, stat.st_mtime_ns, stat.st_size))
    except OSError:
        return None
    return tuple(sorted(entries))


def _catalogue_snapshot(directory: Path, assets_directory: Path, sources: Sequence[Path]) -> _CatalogueSnapshot:
    """Reuse the parsed catalogue while its YAML bytes and asset files are unchanged.

    Every call reads the YAML files in full (they are small) and keys them by
    SHA-256, so an added, removed or edited preset is always seen; only the YAML
    parse and the asset validation of an unchanged catalogue are reused.
    """
    started_ns = time.time_ns()
    newest = [0]
    raw_by_source: dict[Path, tuple[Optional[bytes], Optional[OSError]]] = {}
    yaml_key: list[tuple[str, str]] = []
    cacheable = True
    for source in sources:
        try:
            with source.open("rb") as handle:
                newest[0] = max(newest[0], os.fstat(handle.fileno()).st_mtime_ns)
                raw = handle.read()
        except OSError as exc:
            # A transient read failure must not be remembered.
            raw_by_source[source] = (None, exc)
            cacheable = False
            continue
        raw_by_source[source] = (raw, None)
        yaml_key.append((source.name, hashlib.sha256(raw).hexdigest()))
    assets_key = _assets_fingerprint(assets_directory, newest)
    if assets_key is None or newest[0] > started_ns - _CATALOGUE_SETTLE_NS:
        cacheable = False
    fingerprint = (tuple(sources), tuple(yaml_key), assets_key) if cacheable else None
    cache_key = (str(directory), str(assets_directory))
    if fingerprint is not None:
        with _CATALOGUE_CACHE_LOCK:
            cached = _CATALOGUE_CACHE.get(cache_key)
        if cached is not None and cached.fingerprint == fingerprint:
            return cached
    snapshot = _CatalogueSnapshot(
        fingerprint=fingerprint,
        sources=tuple(sources),
        outcomes={source: _SourceOutcome(*raw_by_source[source]) for source in sources},
    )
    if fingerprint is not None:
        with _CATALOGUE_CACHE_LOCK:
            _CATALOGUE_CACHE.pop(cache_key, None)
            while len(_CATALOGUE_CACHE) >= _CATALOGUE_CACHE_LIMIT:
                _CATALOGUE_CACHE.pop(next(iter(_CATALOGUE_CACHE)))
            _CATALOGUE_CACHE[cache_key] = snapshot
    return snapshot


def clear_authored_style_cache() -> None:
    """Forget every parsed catalogue snapshot."""
    with _CATALOGUE_CACHE_LOCK:
        _CATALOGUE_CACHE.clear()


def _assets_directory_for(styles_directory: Optional[Path]) -> Path:
    directory = styles_directory or AUTHORED_STYLES_DIRECTORY
    return AUTHORED_STYLE_ASSETS_DIRECTORY if styles_directory is None else directory.parent / "authored_style_assets"


def authored_style_directory_is_empty() -> bool:
    """Recognize an empty catalogue with or without its Git directory placeholder."""
    try:
        return all(
            entry.name == ".gitkeep"
            and not entry.is_symlink()
            and entry.is_file()
            and entry.stat().st_size == 0
            for entry in AUTHORED_STYLES_DIRECTORY.iterdir()
        )
    except OSError:
        return False


def load_authored_styles(
    styles_directory: Optional[Path] = None,
    *,
    fail_on_scan_error: bool = False,
) -> list[AuthoredStyle]:
    """Load valid YAML style files in a deterministic order.

    A hand-edited preset must never make the authored API unavailable: unreadable,
    malformed, and duplicate-id files are warned about and skipped.

    The parse is reused across calls while the catalogue's YAML bytes and asset
    files are unchanged (``_catalogue_snapshot``). The exact-reconstruction
    rollout settings are still applied on every call, and every call returns
    fresh style objects and logs the same warnings an uncached load would.
    """
    directory = styles_directory or AUTHORED_STYLES_DIRECTORY
    assets_directory = _assets_directory_for(styles_directory)
    styles: list[AuthoredStyle] = []
    known_ids: set[str] = set()

    try:
        sources = sorted(directory.glob("*.yaml"), key=lambda path: path.name)
    except OSError as exc:
        if fail_on_scan_error:
            raise ValueError("authored_style_catalogue_unavailable") from exc
        LOGGER.warning(
            "Unable to enumerate authored style presets (%s)",
            type(exc).__name__,
        )
        return styles

    snapshot = _catalogue_snapshot(directory, assets_directory, sources)
    for source in sources:
        outcome = snapshot.outcomes[source]
        try:
            data = outcome.mapping(source)
            declared_exact_id = _declared_exact_style_id(data)
            if declared_exact_id is not None and not exact_reconstruction_is_allowed(declared_exact_id):
                # Exact presets are private rollout artefacts.  Gate-disabled or
                # non-allow-listed entries must not enter the public catalogue.
                continue
            style = outcome.style(source, assets_directory, data)
            if style.reference_mode == _EXACT_RECONSTRUCTION and not exact_reconstruction_is_allowed(style.id):
                continue
            if style.id in known_ids:
                raise ValueError(f"{source.name}: duplicate style id '{style.id}'")
        except ValueError as exc:
            # Validation errors are authored below and deliberately describe
            # only preset-relative metadata (never resolved local paths or
            # source bytes). Keep them actionable for operators.
            LOGGER.warning(
                "Skipping invalid authored style %s: %s",
                source.name,
                exc,
            )
            continue
        except (OSError, yaml.YAMLError) as exc:
            LOGGER.warning(
                "Skipping invalid authored style %s (%s)",
                source.name,
                type(exc).__name__,
            )
            continue
        known_ids.add(style.id)
        styles.append(style)

    return sorted(styles, key=lambda style: style.id)


def _declared_exact_style_ids(directory: Path, assets_directory: Path) -> frozenset[str]:
    result: set[str] = set()
    try:
        sources = sorted(directory.glob("*.yaml"), key=lambda path: path.name)
    except OSError:
        return frozenset()
    snapshot = _catalogue_snapshot(directory, assets_directory, sources)
    for source in sources:
        try:
            style_id = _declared_exact_style_id(snapshot.outcomes[source].mapping(source))
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if style_id is not None:
            result.add(style_id)
    return frozenset(result)


def resolve_authored_style(
    style_id: Optional[str],
    styles_directory: Optional[Path] = None,
) -> AuthoredStyle:
    """Resolve a preset, falling back to the default style for unknown IDs."""
    styles = load_authored_styles(styles_directory)
    by_id = {style.id: style for style in styles}
    requested_id = (style_id or "").strip() or DEFAULT_AUTHORED_STYLE_ID
    requested_id = canonical_authored_style_id(requested_id, by_id)
    resolved = by_id.get(requested_id)
    if resolved is not None:
        return resolved
    if requested_id != DEFAULT_AUTHORED_STYLE_ID:
        directory = styles_directory or AUTHORED_STYLES_DIRECTORY
        known_exact_ids = (
            _declared_exact_style_ids(directory, _assets_directory_for(styles_directory))
            | _configured_exact_style_ids()
        )
        if requested_id in known_exact_ids:
            if not exact_reconstruction_is_allowed(requested_id):
                raise AuthoredExactReconstructionUnavailableError(
                    f"Exact reconstruction style '{requested_id}' is disabled or not allow-listed"
                )
            raise AuthoredExactReconstructionUnavailableError(
                f"Exact reconstruction style '{requested_id}' failed preset validation"
            )
    if resolved is None and requested_id != DEFAULT_AUTHORED_STYLE_ID:
        # A specific style was asked for but doesn't exist (e.g. a CLI/API typo);
        # surface it instead of silently shipping a default-styled deck.
        LOGGER.warning(
            "Unknown authored style %r; falling back to the default style",
            requested_id,
        )
    return by_id.get(DEFAULT_AUTHORED_STYLE_ID) or _BUILTIN_DEFAULT_STYLE
