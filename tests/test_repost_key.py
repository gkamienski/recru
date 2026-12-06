from datetime import UTC, datetime, timedelta

import pytest
from app.ingestion import repost
from app.ingestion.repost import (
    applied_cooldown_cutoff,
    compute_repost_key,
    normalize_company,
    normalize_title,
)


def test_repost_key_ignores_case_diacritics_and_punctuation() -> None:
    assert compute_repost_key("Programista Python – Senior", "Łódzka Firma") == (
        compute_repost_key("programista python senior", "lodzka firma")
    )


def test_repost_key_ignores_gender_markers_in_title() -> None:
    assert normalize_title("Backend Developer (k/m)") == "backend developer"
    assert normalize_title("Backend Developer (m/f/d)") == "backend developer"
    assert compute_repost_key("Backend Developer (K/M)", "Acme") == compute_repost_key(
        "Backend Developer", "Acme"
    )


@pytest.mark.parametrize(
    "company",
    ["Acme", "ACME Sp. z o.o.", "Acme sp. z o.o. sp.k.", "Acme S.A.", "Acme GmbH", "Acme, Inc."],
)
def test_repost_key_ignores_legal_form_suffixes(company: str) -> None:
    assert normalize_company(company) == "acme"


def test_repost_key_keeps_different_jobs_apart() -> None:
    assert compute_repost_key("Backend Developer", "Acme") != compute_repost_key(
        "Frontend Developer", "Acme"
    )
    assert compute_repost_key("Backend Developer", "Acme") != compute_repost_key(
        "Backend Developer", "Globex"
    )


def test_company_that_is_only_a_suffix_word_is_kept() -> None:
    # "AG" alone is the whole name, not a suffix to strip.
    assert normalize_company("AG") == "ag"


class _Settings:
    def __init__(self, days: int) -> None:
        self.applied_cooldown_days = days


def test_applied_cooldown_cutoff_is_days_before_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repost, "get_settings", lambda: _Settings(30))
    now = datetime(2026, 12, 6, tzinfo=UTC)
    assert applied_cooldown_cutoff(now) == now - timedelta(days=30)


def test_applied_cooldown_cutoff_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repost, "get_settings", lambda: _Settings(0))
    assert applied_cooldown_cutoff() is None
