from datetime import UTC, datetime, timedelta

import pytest
from app.db.models import Offer
from app.ingestion import expiry
from app.ingestion.expiry import (
    SNAPSHOT_CONNECTORS,
    _prefix,
    expired_clause,
    expiry_cutoff,
    offer_is_expired,
)
from app.ingestion.normalize import COMPANY_CAREERS, JUSTJOINIT
from sqlalchemy.dialects import postgresql

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


class _Settings:
    def __init__(self, days: int) -> None:
        self.offer_max_age_days = days


@pytest.fixture
def max_age_30(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(expiry, "get_settings", lambda: _Settings(30))


@pytest.fixture
def age_rule_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(expiry, "get_settings", lambda: _Settings(0))


def _offer(**fields: object) -> Offer:
    defaults: dict[str, object] = {
        "posted_at": None,
        "created_at": NOW,
        "closed_at": None,
    }
    defaults.update(fields)
    return Offer(**defaults)


def test_company_careers_is_a_snapshot_connector() -> None:
    assert COMPANY_CAREERS in SNAPSHOT_CONNECTORS


@pytest.mark.usefixtures("max_age_30")
def test_expiry_cutoff_is_max_age_before_now() -> None:
    assert expiry_cutoff(NOW) == NOW - timedelta(days=30)


@pytest.mark.usefixtures("age_rule_off")
def test_expiry_cutoff_none_when_age_rule_disabled() -> None:
    assert expiry_cutoff(NOW) is None


@pytest.mark.usefixtures("max_age_30")
@pytest.mark.parametrize(
    ("fields", "connector", "expected"),
    [
        ({"posted_at": NOW - timedelta(days=31)}, JUSTJOINIT, True),
        ({"posted_at": NOW - timedelta(days=29)}, JUSTJOINIT, False),
        # No posted_at: first-seen date decides.
        ({"created_at": NOW - timedelta(days=40)}, JUSTJOINIT, True),
        # Snapshot sources ignore age entirely...
        ({"posted_at": NOW - timedelta(days=400)}, COMPANY_CAREERS, False),
        # ...but a closed offer is expired for any source.
        ({"closed_at": NOW - timedelta(days=1)}, COMPANY_CAREERS, True),
        ({"closed_at": NOW - timedelta(days=1)}, JUSTJOINIT, True),
    ],
)
def test_offer_is_expired(fields: dict[str, object], connector: str, expected: bool) -> None:
    assert offer_is_expired(_offer(**fields), connector, NOW) is expected


@pytest.mark.usefixtures("age_rule_off")
def test_offer_is_expired_only_when_closed_if_age_rule_disabled() -> None:
    assert offer_is_expired(_offer(posted_at=NOW - timedelta(days=400)), JUSTJOINIT, NOW) is False
    assert offer_is_expired(_offer(closed_at=NOW), JUSTJOINIT, NOW) is True


def _sql(clause: object) -> str:
    return str(clause.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]


@pytest.mark.usefixtures("max_age_30")
def test_expired_clause_combines_closed_and_age_rules() -> None:
    sql = _sql(expired_clause(NOW))

    assert "offers.closed_at IS NOT NULL" in sql
    assert "coalesce(sources.connector" in sql
    assert "coalesce(offers.posted_at, offers.created_at)" in sql


@pytest.mark.usefixtures("age_rule_off")
def test_expired_clause_is_closed_only_when_age_rule_disabled() -> None:
    assert _sql(expired_clause(NOW)) == "offers.closed_at IS NOT NULL"


@pytest.mark.parametrize(
    ("external_id", "expected"),
    [
        ("greenhouse:acme:123", "greenhouse:acme:"),
        ("ashby:acme:uuid:with:colons", "ashby:acme:"),
        ("legacy-id", None),
    ],
)
def test_prefix(external_id: str, expected: str | None) -> None:
    assert _prefix(external_id) == expected
