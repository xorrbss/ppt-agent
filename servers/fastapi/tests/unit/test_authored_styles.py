import asyncio
import logging
import subprocess
from pathlib import Path

import httpx
from fastapi import FastAPI
from PIL import Image
import pytest

from api.v1.ppt.endpoints.authored import AUTHORED_ROUTER
from utils.llm_calls.author_slide_effort import EXACT_RECONSTRUCTION
from utils.llm_calls.author_slide_options import STYLE_REFERENCE
from utils.authored_styles import (
    authored_style_directory_is_empty,
    AUTHORED_STYLES_DIRECTORY,
    load_authored_styles,
    resolve_authored_style,
)
from utils.svg_template_rules import AUTOMATIC_SOURCE_DESIGN, resolve_source_template_style


def _write(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _write_exact_image(path: Path) -> None:
    Image.new("RGB", (1280, 720), "#123456").save(path, format="PNG")


@pytest.fixture
def shipped_catalogue(tmp_path, monkeypatch):
    """Only ship the empty directory marker. Ignore local style drafts."""
    root = AUTHORED_STYLES_DIRECTORY
    files = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.yaml"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    assert not [name for name in files.stdout.decode().split("\0") if name and (root / name).exists()]
    marker = root / ".gitkeep"
    assert marker.is_file() and not marker.is_symlink()
    (tmp_path / marker.name).write_bytes(marker.read_bytes())
    monkeypatch.setattr("utils.authored_styles.AUTHORED_STYLES_DIRECTORY", tmp_path)
    return tmp_path


def test_load_authored_styles_keeps_legacy_yaml_compatible(tmp_path):
    _write(
        tmp_path / "zeta.yaml",
        "id: zeta\nname: Zeta\ndescription: Z\npreview:\n  bg: '#000000'\n  accent: '#FFFFFF'\nbrief: zeta brief\n",
    )
    _write(
        tmp_path / "alpha.yaml",
        "id: alpha\nname: Alpha\ndescription: A\npreview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: alpha brief\n",
    )

    styles = load_authored_styles(tmp_path)

    assert [style.id for style in styles] == ["alpha", "zeta"]
    assert styles[0].brief == "alpha brief"
    assert styles[0].category == "general"
    assert styles[0].tags == []
    assert styles[0].use_cases == []
    assert styles[0].preview_palette is None
    assert styles[0].preview_variant is None
    assert styles[0].public_dict() == {
        "id": "alpha",
        "name": "Alpha",
        "description": "A",
        "category": "general",
        "tags": [],
        "use_cases": [],
        "preview": {"bg": "#FFFFFF", "accent": "#000000"},
    }


def _write_research_style(tmp_path):
    _write(
        tmp_path / "research.yaml",
        """id: research
name: Research
description: Evidence-led
category: research
tags:
  - Evidence
  - Academic
use_cases:
  - Literature review
preview:
  bg: '#F8FAFC'
  accent: '#2563EB'
  palette:
    - '#F8FAFC'
    - '#0F172A'
    - '#2563EB'
  variant: evidence-grid
brief: structured private brief
""",
    )


def test_load_authored_styles_parses_rich_public_metadata(tmp_path):
    _write_research_style(tmp_path)
    style = load_authored_styles(tmp_path)[0]

    assert style.category == "research"
    assert style.tags == ["Evidence", "Academic"]
    assert style.use_cases == ["Literature review"]
    assert style.preview_palette == ["#F8FAFC", "#0F172A", "#2563EB"]
    assert style.preview_variant == "evidence-grid"
    assert style.public_dict() == {
        "id": "research",
        "name": "Research",
        "description": "Evidence-led",
        "category": "research",
        "tags": ["Evidence", "Academic"],
        "use_cases": ["Literature review"],
        "preview": {
            "bg": "#F8FAFC",
            "accent": "#2563EB",
            "palette": ["#F8FAFC", "#0F172A", "#2563EB"],
            "variant": "evidence-grid",
        },
    }


def test_load_authored_styles_warns_and_skips_broken_or_duplicate_files(tmp_path, caplog):
    _write(
        tmp_path / "default.yaml",
        "id: default\nname: Default\ndescription: D\npreview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: default brief\n",
    )
    _write(tmp_path / "broken.yaml", "id: [not valid")
    _write(
        tmp_path / "duplicate.yaml",
        "id: default\nname: Duplicate\ndescription: D\npreview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: duplicate brief\n",
    )
    _write(tmp_path / "missing-brief.yaml", "id: incomplete\nname: X\ndescription: X\npreview: {}\n")

    styles = load_authored_styles(tmp_path)

    assert [style.id for style in styles] == ["default"]
    assert caplog.text.count("Skipping invalid authored style") == 3


def test_load_authored_styles_validates_all_preview_colors(tmp_path, caplog):
    base = "id: {id}\nname: Invalid\ndescription: D\npreview:\n{preview}\nbrief: private\n"
    invalid_previews = {
        "short-bg": "  bg: '#FFF'\n  accent: '#000000'",
        "missing-hash": "  bg: 'FFFFFF'\n  accent: '#000000'",
        "bad-accent": "  bg: '#FFFFFF'\n  accent: '#12345G'",
        "bad-palette": (
            "  bg: '#FFFFFF'\n  accent: '#000000'\n"
            "  palette:\n    - '#2563EB'\n    - '#12345G'"
        ),
    }
    for style_id, preview in invalid_previews.items():
        _write(
            tmp_path / f"{style_id}.yaml",
            base.format(id=style_id, preview=preview),
        )

    assert load_authored_styles(tmp_path) == []
    assert caplog.text.count("Skipping invalid authored style") == len(
        invalid_previews
    )
    assert "must be a #RRGGBB color" in caplog.text


def test_load_authored_styles_rejects_invalid_metadata_shapes(tmp_path, caplog):
    base = (
        "id: {id}\nname: Invalid\ndescription: D\n{metadata}"
        "preview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: private\n"
    )
    invalid_metadata = {
        "bad-category": "category: sales\n",
        "bad-tags": "tags: not-a-list\n",
        "bad-use-cases": "use_cases:\n  - valid\n  - 42\n",
        "bad-variant": "",
    }
    for style_id, metadata in invalid_metadata.items():
        if style_id == "bad-variant":
            content = (
                "id: bad-variant\nname: Invalid\ndescription: D\npreview:\n"
                "  bg: '#FFFFFF'\n  accent: '#000000'\n  variant: Not_English\n"
                "brief: private\n"
            )
        else:
            content = base.format(id=style_id, metadata=metadata)
        _write(tmp_path / f"{style_id}.yaml", content)

    assert load_authored_styles(tmp_path) == []
    assert caplog.text.count("Skipping invalid authored style") == len(
        invalid_metadata
    )


def test_resolve_authored_style_falls_back_to_default_for_empty_or_unknown_id(tmp_path):
    _write(
        tmp_path / "default.yaml",
        "id: default\nname: Default\ndescription: D\npreview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: default brief\n",
    )

    for requested_id in (None, "", "   ", "does-not-exist"):
        style = resolve_authored_style(requested_id, tmp_path)
        assert style.id == "default"
        assert style.brief == "default brief"


def test_resolve_authored_style_warns_only_for_an_unknown_named_id(tmp_path, caplog):
    _write(
        tmp_path / "default.yaml",
        "id: default\nname: Default\ndescription: D\npreview:\n  bg: '#FFFFFF'\n  accent: '#000000'\nbrief: default brief\n",
    )

    with caplog.at_level(logging.WARNING):
        resolve_authored_style("stategic-navy", tmp_path)  # typo of a real style
    assert "Unknown authored style 'stategic-navy'" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        resolve_authored_style(None, tmp_path)
        resolve_authored_style("default", tmp_path)
    assert "Unknown authored style" not in caplog.text


def test_resolve_authored_style_uses_builtin_default_when_default_file_is_broken(tmp_path):
    _write(tmp_path / "default.yaml", "id: [not valid")

    style = resolve_authored_style("does-not-exist", tmp_path)

    assert style.id == "default"
    assert style.name == "기본 블루프린트"
    assert style.description == "깔끔한 흰 바탕과 브랜드 블루로 구성한 범용 프레젠테이션 스타일"
    assert style.preview_bg == "#F8FAFC"


def test_load_authored_style_resolves_safe_reference_assets(tmp_path):
    styles_dir = tmp_path / "styles"
    assets_dir = tmp_path / "authored_style_assets" / "pilot"
    styles_dir.mkdir()
    assets_dir.mkdir(parents=True)
    (assets_dir / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    _write(
        styles_dir / "pilot.yaml",
        """id: pilot
name: Pilot
description: Visual pilot
preview:
  bg: '#07130F'
  accent: '#35F2C2'
  image: pilot/cover.png
design_tokens:
  primary: '#35F2C2'
  background: '#07130F'
  heading_font: Space Grotesk
  body_font: Noto Sans KR
reference_images:
  cover:
    - pilot/cover.png
brief: private
""",
    )

    style = load_authored_styles(styles_dir)[0]

    assert style.preview_image == (assets_dir / "cover.png").resolve()
    assert style.reference_images["cover"] == (style.preview_image,)
    assert style.primary_color == "#35F2C2"
    assert style.body_font == "Noto Sans KR"
    assert style.public_dict()["preview"]["image"].endswith("/pilot/preview")


def test_authored_style_reference_mode_defaults_to_style_reference(tmp_path):
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    _write(
        styles_dir / "legacy.yaml",
        """id: legacy
name: Legacy
description: Legacy reference style
preview:
  bg: '#FFFFFF'
  accent: '#000000'
brief: legacy brief
""",
    )

    style = load_authored_styles(styles_dir)[0]

    assert style.reference_mode == STYLE_REFERENCE


def test_authored_style_reference_mode_allows_exact_reconstruction_opt_in(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AUTHORED_EXACT_RECONSTRUCTION_ENABLED", "true")
    monkeypatch.setenv("AUTHORED_EXACT_STYLE_IDS", "exact")
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    assets_dir = tmp_path / "authored_style_assets" / "exact"
    assets_dir.mkdir(parents=True)
    _write_exact_image(assets_dir / "source.png")
    _write(
        styles_dir / "exact.yaml",
        """id: exact
name: Exact
description: Faithful reconstruction reference style
preview:
  bg: '#FFFFFF'
  accent: '#000000'
reference_mode: exact_reconstruction
slide_reference_images:
  - slide_index: 0
    source: exact/source.png
brief: exact brief
""",
    )

    style = load_authored_styles(styles_dir)[0]

    assert style.reference_mode == EXACT_RECONSTRUCTION
    assert style.slide_reference_indices == (0,)
    assert "reference_mode" not in style.public_dict()
    assert "slide_reference_images" not in style.public_dict()
    assert "assets_root" not in style.public_dict()


def test_authored_style_rejects_exact_reconstruction_without_reference(
    tmp_path, caplog, monkeypatch
):
    monkeypatch.setenv("AUTHORED_EXACT_RECONSTRUCTION_ENABLED", "true")
    monkeypatch.setenv(
        "AUTHORED_EXACT_STYLE_IDS",
        "exact-without-source",
    )
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    _write(
        styles_dir / "exact-without-source.yaml",
        """id: exact-without-source
name: Exact without source
description: Invalid exact reconstruction preset
preview:
  bg: '#FFFFFF'
  accent: '#000000'
reference_mode: exact_reconstruction
brief: exact brief
""",
    )

    with caplog.at_level(logging.WARNING):
        assert load_authored_styles(styles_dir) == []

    assert "requires readable slide_reference_images" in caplog.text


def test_authored_style_rejects_unknown_reference_mode(tmp_path, caplog):
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    _write(
        styles_dir / "invalid-mode.yaml",
        """id: invalid-mode
name: Invalid mode
description: Invalid mode style
preview:
  bg: '#FFFFFF'
  accent: '#000000'
reference_mode: REINTERPRET_IT
brief: invalid mode brief
""",
    )

    with caplog.at_level(logging.WARNING):
        assert load_authored_styles(styles_dir) == []

    assert "reference_mode" in caplog.text


def test_load_authored_style_rejects_reference_path_traversal(tmp_path, caplog):
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    _write(
        styles_dir / "unsafe.yaml",
        """id: unsafe
name: Unsafe
description: Unsafe
preview:
  bg: '#FFFFFF'
  accent: '#000000'
  image: ../secret.png
brief: private
""",
    )

    assert load_authored_styles(styles_dir) == []
    assert "must stay inside authored_style_assets" in caplog.text


def test_authored_catalogue_is_intentionally_empty(shipped_catalogue):
    assert load_authored_styles(fail_on_scan_error=True) == []
    assert authored_style_directory_is_empty()
    assert resolve_source_template_style("default", allow_automatic_design=True) is AUTOMATIC_SOURCE_DESIGN
    with pytest.raises(ValueError, match="svg_source_template_unavailable"):
        resolve_source_template_style("default")

    _write(shipped_catalogue / ".gitkeep", "unexpected")
    assert not authored_style_directory_is_empty()
    _write(shipped_catalogue / ".gitkeep", "")
    _write(shipped_catalogue / "unrecognized.txt", "")
    assert not authored_style_directory_is_empty()


def test_authored_styles_api_hides_briefs_and_returns_exact_catalogue(shipped_catalogue):
    app = FastAPI()
    app.include_router(AUTHORED_ROUTER, prefix="/api/v1/ppt")

    async def fetch(path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            return await client.get(path)

    response = asyncio.run(fetch("/api/v1/ppt/authored/styles"))

    assert response.status_code == 200
    assert response.json() == []
    for route in ("default/preview", "academic-edge/samples/1"):
        assert asyncio.run(fetch(f"/api/v1/ppt/authored/styles/{route}")).status_code == 404

    _write_research_style(shipped_catalogue)
    response = asyncio.run(fetch("/api/v1/ppt/authored/styles"))
    assert response.status_code == 200
    style, = response.json()
    assert style["id"] == "research"
    assert set(style) == {
        "id", "name", "description", "category", "tags", "use_cases", "preview",
        "supportedAspectRatios", "supportedCanvases",
    }
    assert style["preview"]["variant"] == "evidence-grid"
    assert "structured private brief" not in response.text
