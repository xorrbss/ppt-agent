"""public-default/v7 carries owner_active_generation = 2 on every fresh database."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from migration_revision_contract import REVISION_PUBLIC_OWNER_GENERATION_V7
from services.public_policy_versions import PUBLIC_DEFAULT_POLICY_VERSION

REVISION_BEFORE_V7 = "e7b2d4f6a8c1"


def _config(database_url: str) -> Config:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "alembic")
    )
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _rows(engine) -> dict[str, dict]:
    with engine.connect() as connection:
        return {
            row["version"]: dict(row)
            for row in connection.execute(text("SELECT * FROM public_policy_profiles"))
            .mappings()
            .all()
        }


def test_default_policy_version_is_v7() -> None:
    assert PUBLIC_DEFAULT_POLICY_VERSION == "public-default/v7"


def test_fresh_database_default_policy_allows_two_active_generations_per_owner(
    tmp_path,
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'policy-v7.db').as_posix()}"
    config = _config(database_url)
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        rows = _rows(engine)
        default = rows[PUBLIC_DEFAULT_POLICY_VERSION]
        assert default["owner_active_generation"] == 2
        # Earlier versions stay frozen at 1 so pinned operations keep their digest.
        for version in ("v1", "v2", "v3", "v4", "v5", "v6"):
            assert rows[f"public-default/{version}"]["owner_active_generation"] == 1

        # Only the owner column differs from v6.
        v6 = rows["public-default/v6"]
        differing = {
            column
            for column, value in default.items()
            if column not in {"version", "created_at"} and v6[column] != value
        }
        assert differing == {"owner_active_generation"}

        command.downgrade(config, REVISION_BEFORE_V7)
        remaining = _rows(engine)
        assert "public-default/v7" not in remaining
        assert remaining["public-default/v6"] == v6
        command.upgrade(config, REVISION_PUBLIC_OWNER_GENERATION_V7)
        assert _rows(engine)[PUBLIC_DEFAULT_POLICY_VERSION][
            "owner_active_generation"
        ] == 2
    finally:
        engine.dispose()
