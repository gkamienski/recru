"""Load the active Profile from a JSON file on API startup.

Lets a developer keep their own profile as a plain file (e.g. `profiles/default_profile.json`,
gitignored) instead of re-entering it through the editor after every database reset. When
`Settings.default_profile_path` points at an existing file, the lifespan hook validates it
against the `Profile` schema and upserts it as the active profile. The file is the source of
truth while it exists: edits made in the UI are overwritten on the next API start.
"""

import logging
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.profile_repo import upsert_active_profile
from app.schemas.profile import Profile

logger = logging.getLogger(__name__)


class DefaultProfileError(Exception):
    pass


def load_default_profile(path: Path) -> Profile | None:
    if not path.is_file():
        return None
    try:
        return Profile.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise DefaultProfileError(f"invalid default profile file {path}: {exc}") from exc


async def apply_default_profile(session: AsyncSession, path_setting: str) -> bool:
    """Upsert the profile from `path_setting` as the active one; return whether it was applied.

    An empty `path_setting` disables the feature. A missing file is a no-op; an invalid file
    is logged and skipped so a typo never stops the API from starting.
    """
    if not path_setting:
        return False
    path = Path(path_setting)
    try:
        profile = load_default_profile(path)
    except DefaultProfileError:
        logger.exception("skipping default profile")
        return False
    if profile is None:
        logger.info("no default profile file at %s, skipping", path)
        return False
    await upsert_active_profile(session, profile)
    logger.info("applied default profile from %s", path)
    return True
