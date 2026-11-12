"""The style catalogue parse is reused only while the catalogue is unchanged."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import pytest
import yaml

from utils import authored_styles
from utils.authored_styles import (
    clear_authored_style_cache,
    load_authored_styles,
    resolve_authored_style,
)


_OLD_NS = time.time_ns() - 3_600 * 1_000_000_000


def _style_yaml(style_id: str, *, name: str = "Name", image: str | None = None) -> str:
    preview = '  bg: "#FFFFFF"\n  accent: "#112233"\n'
    if image is not None:
        preview += f"  image: {image}\n"
    return (
        f"id: {style_id}\nname: {name}\ndescription: Description\n"
        f"brief: Brief\ntags: [one]\npreview:\n{preview}"
    )


def _settle(path: Path, offset_ns: int = 0) -> None:
    """Give a file an mtime older than the cache's settle window."""
    os.utime(path, ns=(_OLD_NS + offset_ns, _OLD_NS + offset_ns))


def _write(path: Path, content: str | bytes, offset_ns: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        content = content.encode("utf-8")
    path.write_bytes(content)
    _settle(path, offset_ns)


@pytest.fixture
def catalogue(tmp_path):
    clear_authored_style_cache()
    styles = tmp_path / "authored_styles"
    (tmp_path / "authored_style_assets").mkdir()
    _settle(tmp_path / "authored_style_assets")
    _write(styles / "alpha.yaml", _style_yaml("alpha"))
    _write(styles / "beta.yaml", _style_yaml("beta"))
    yield styles
    clear_authored_style_cache()


@pytest.fixture
def parse_counter(monkeypatch):
    calls = {"count": 0}
    original = yaml.safe_load

    def counting(stream):
        calls["count"] += 1
        return original(stream)

    monkeypatch.setattr(authored_styles.yaml, "safe_load", counting)
    return calls


def test_unchanged_catalogue_is_parsed_once(catalogue, parse_counter):
    first = load_authored_styles(catalogue)
    second = load_authored_styles(catalogue)
    resolve_authored_style("beta", catalogue)

    assert [style.id for style in first] == [style.id for style in second] == ["alpha", "beta"]
    assert first == second
    assert parse_counter["count"] == 2


def test_each_call_returns_independent_objects(catalogue):
    first = load_authored_styles(catalogue)
    first[0].tags.append("mutated")

    second = load_authored_styles(catalogue)

    assert first[0] is not second[0]
    assert second[0].tags == ["one"]


def test_edited_preset_is_seen_even_with_same_size_and_old_mtime(catalogue, parse_counter):
    assert load_authored_styles(catalogue)[0].name == "Name"
    # Same length and an even older timestamp: only the content differs.
    _write(catalogue / "alpha.yaml", _style_yaml("alpha", name="Nane"), offset_ns=-1_000)

    assert load_authored_styles(catalogue)[0].name == "Nane"
    assert parse_counter["count"] == 4  # the new snapshot parses both presets again


def test_added_and_removed_presets_are_seen(catalogue):
    assert [style.id for style in load_authored_styles(catalogue)] == ["alpha", "beta"]

    _write(catalogue / "gamma.yaml", _style_yaml("gamma"))
    assert [style.id for style in load_authored_styles(catalogue)] == ["alpha", "beta", "gamma"]

    (catalogue / "beta.yaml").unlink()
    assert [style.id for style in load_authored_styles(catalogue)] == ["alpha", "gamma"]


def test_asset_change_invalidates_the_parse(catalogue):
    _write(catalogue / "alpha.yaml", _style_yaml("alpha", image="previews/alpha.png"))
    assert load_authored_styles(catalogue)[0].preview_image is None

    asset = catalogue.parent / "authored_style_assets" / "previews" / "alpha.png"
    _write(asset, b"\x89PNG\r\n\x1a\n")
    _settle(asset.parent)

    assert load_authored_styles(catalogue)[0].preview_image == asset.resolve()

    asset.unlink()
    assert load_authored_styles(catalogue)[0].preview_image is None


def test_recently_written_catalogue_is_not_reused(catalogue, parse_counter):
    (catalogue / "alpha.yaml").write_text(_style_yaml("alpha"), encoding="utf-8")

    load_authored_styles(catalogue)
    load_authored_styles(catalogue)

    assert parse_counter["count"] == 4


def test_invalid_preset_is_reported_on_every_load(catalogue, caplog):
    _write(catalogue / "broken.yaml", "id: broken\n")
    caplog.set_level(logging.WARNING, logger=authored_styles.LOGGER.name)

    for _ in range(2):
        assert [style.id for style in load_authored_styles(catalogue)] == ["alpha", "beta"]

    skipped = [record for record in caplog.records if "broken.yaml" in record.getMessage()]
    assert len(skipped) == 2
    assert all("'preview' must be a mapping" in record.getMessage() for record in skipped)


def test_unreadable_yaml_is_skipped_like_an_uncached_load(catalogue, caplog):
    _write(catalogue / "bad.yaml", b"\xff\xfe not utf-8")
    caplog.set_level(logging.WARNING, logger=authored_styles.LOGGER.name)

    for _ in range(2):
        assert [style.id for style in load_authored_styles(catalogue)] == ["alpha", "beta"]

    assert sum("bad.yaml" in record.getMessage() for record in caplog.records) == 2


def test_cached_builtin_catalogue_matches_an_uncached_parse():
    clear_authored_style_cache()
    uncached = load_authored_styles()
    cached = load_authored_styles()
    clear_authored_style_cache()

    assert cached == uncached
    assert [style.id for style in cached] == [style.id for style in uncached]
