from pathlib import Path

import pytest
from app.db.default_profile import apply_default_profile
from app.db.profile_repo import DEFAULT_PROFILE_NAME, get_active_profile
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.conftest import reset_test_profiles

_TEST_PROFILE_NAMES = [DEFAULT_PROFILE_NAME]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_apply_default_profile_upserts_file_as_active_profile(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await reset_test_profiles(db_session, _TEST_PROFILE_NAMES)
    path = tmp_path / "default_profile.json"
    path.write_text(
        '{"headline": "Backend Developer", "skills": [{"name": "C#", "hard": true}]}',
        encoding="utf-8",
    )

    applied = await apply_default_profile(db_session, str(path))
    await db_session.commit()

    assert applied is True
    row = await get_active_profile(db_session)
    assert row is not None
    assert row.data["headline"] == "Backend Developer"
    assert row.data["skills"][0]["name"] == "C#"
    assert row.data["skills"][0]["hard"] is True

    await reset_test_profiles(db_session, _TEST_PROFILE_NAMES)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_apply_default_profile_is_noop_when_file_missing(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await reset_test_profiles(db_session, _TEST_PROFILE_NAMES)

    applied = await apply_default_profile(db_session, str(tmp_path / "missing.json"))

    assert applied is False
    assert await get_active_profile(db_session) is None
