"""Explicit whole-box replacements on an authorized, immutable source page.

Resolve the parent and selection server-side. A revision detects stale edits;
it grants no access. Replay the saved batch on the same parent before deriving
page roles or plans, and publish the result under a new document.
"""

from collections.abc import Sequence
from copy import deepcopy
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.studio_v2.composition import compose
from utils.hashing import canonical_json_sha256, is_sha256_hex

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True,
        revalidate_instances="always",
    )


class EditableItem(_Frozen):
    item_id: str = Field(min_length=1)
    text: str
    digest: Digest
    x: float
    y: float
    w: float
    h: float


class SourceEdit(_Frozen):
    item_id: str = Field(min_length=1)
    expected_digest: Digest
    text: str

    @field_validator("text")
    @classmethod
    def _literal_text(cls, value: str) -> str:
        # The renderer strips edges and expands tabs and soft breaks. Require
        # an explicit displayable replacement instead of rewriting user input.
        if not value or value != value.strip() or any(
            (ord(c) < 32 and c != "\n") or 0xD800 <= ord(c) <= 0xDFFF or c in "\ufffe\uffff" for c in value
        ):
            raise ValueError("Invalid source replacement text")
        return value


class SourceEditBatch(_Frozen):
    revision: Digest
    page: int = Field(gt=0)
    edits: tuple[SourceEdit, ...] = Field(min_length=1)

    @field_validator("edits", mode="before")
    @classmethod
    def _freeze_list(cls, value):
        return tuple(value) if isinstance(value, list) else value


def source_revision(document_id: UUID | str, source_sha256: str, numbers: Sequence[int]) -> str:
    """Bind the verified source and ordered original slide numbers to one parent."""
    if not isinstance(document_id, (UUID, str)) or not str(document_id).strip():
        raise ValueError("Invalid source document")
    pages = tuple(numbers)
    if (
        not is_sha256_hex(source_sha256) or not pages
        or any(type(n) is not int or n < 1 for n in pages)
        or len(set(pages)) != len(pages)
    ):
        raise ValueError("Invalid source revision inputs")
    return canonical_json_sha256(["studio-source-edits/v1", str(document_id), source_sha256, pages])


def editable_items(raw: dict) -> tuple[EditableItem, ...]:
    """Expose slide text in source order, excluding even text drawn as grid cells."""
    grid_ids = {key for grid in compose(raw).grids for key in grid.ids}
    return tuple(
        EditableItem(
            item_id=item["id"], text=item["text"], digest=canonical_json_sha256(item["text"]),
            x=item["x"], y=item["y"], w=item["w"], h=item["h"],
        )
        for item in raw["items"]
        if item["kind"] == "text" and item["id"] not in grid_ids and item["text"].strip()
    )


def _check(raw: dict, batch: SourceEditBatch, revision: str) -> dict[str, str]:
    if (
        revision != batch.revision or type(raw["number"]) is not int
        or raw["number"] != batch.page
    ):
        raise ValueError("Source revision or page mismatch")
    available = {item.item_id: item for item in editable_items(raw)}
    replacements = {}
    for edit in batch.edits:
        item = available.get(edit.item_id)
        if item is None or edit.item_id in replacements:
            raise ValueError("Unknown or repeated source edit target")
        if edit.expected_digest != item.digest:
            raise ValueError("Stale source text")
        if edit.text == item.text:
            raise ValueError("Unchanged source text")
        replacements[edit.item_id] = edit.text
    return replacements


def validate_edits(
    raw: dict, edits: Sequence[SourceEdit | dict], *, page: int, revision: str,
    expected_revision: str,
) -> SourceEditBatch:
    """Validate against the trusted revision and a page from its authorized selection."""
    batch = SourceEditBatch.model_validate(
        {"revision": expected_revision, "page": page, "edits": edits}
    )
    _check(raw, batch, revision)
    return batch


def apply_edits(raw: dict, batch: SourceEditBatch | dict, *, revision: str) -> dict:
    """Recheck the entire batch on replay before changing any copied fields."""
    replacements = _check(raw, SourceEditBatch.model_validate(batch), revision)
    result = deepcopy(raw)
    for item in result["items"]:
        if item["id"] in replacements:
            item["text"] = replacements[item["id"]]
            # Offsets from the original runs cannot be applied to replacement copy.
            item.pop("color_runs", None)
    return result
