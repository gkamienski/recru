from pathlib import Path
from typing import cast

import pytest
from app.db.default_profile import (
    DefaultProfileError,
    apply_default_profile,
    load_default_profile,
)
from sqlalchemy.ext.asyncio import AsyncSession

REPO_ROOT = Path(__file__).parent.parent


def test_load_default_profile_returns_none_when_file_missing(tmp_path: Path) -> None:
    assert load_default_profile(tmp_path / "missing.json") is None


def test_load_default_profile_parses_valid_file(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    path.write_text(
        '{"skills": [{"name": "C#", "hard": true}], "languages": [{"name": "Polish"}]}',
        encoding="utf-8",
    )

    profile = load_default_profile(path)

    assert profile is not None
    assert [skill.name for skill in profile.skills] == ["C#"]
    assert profile.skills[0].hard is True
    assert [language.name for language in profile.languages] == ["Polish"]


def test_load_default_profile_raises_on_invalid_file(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    path.write_text('{"skills": [{"name": ""}]}', encoding="utf-8")

    with pytest.raises(DefaultProfileError):
        load_default_profile(path)


def test_example_default_profile_is_valid() -> None:
    assert load_default_profile(REPO_ROOT / "profiles" / "default_profile.example.json")


@pytest.mark.asyncio
async def test_apply_default_profile_is_noop_when_path_setting_empty() -> None:
    # An empty setting must return before touching the session at all.
    assert await apply_default_profile(cast(AsyncSession, object()), "") is False


@pytest.mark.asyncio
async def test_apply_default_profile_skips_invalid_file_without_raising(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    path.write_text("not json", encoding="utf-8")

    assert await apply_default_profile(cast(AsyncSession, object()), str(path)) is False
