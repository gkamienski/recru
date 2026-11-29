import pytest
from app.ingestion.salary_pl import (
    amount_is_gross,
    b2b_net_from_invoice,
    contract_kind,
    estimate,
    uop_gross_from_net,
    uop_net_from_gross,
)


@pytest.mark.parametrize(
    ("gross", "net"),
    [
        # Annual-average take-home under the 2026 rules described in salary_pl.py.
        (10_000, 7_147),
        (15_000, 10_017),
        (20_000, 12_562),
        (30_000, 18_082),
    ],
)
def test_uop_net_from_gross(gross: int, net: int) -> None:
    assert round(uop_net_from_gross(gross)) == net


@pytest.mark.parametrize("gross", [4_806, 12_345, 25_000, 60_000])
def test_uop_gross_from_net_inverts_forward(gross: int) -> None:
    assert uop_gross_from_net(uop_net_from_gross(gross)) == pytest.approx(gross, abs=1)


@pytest.mark.parametrize(
    ("invoice", "net"),
    [(15_000, 10_707), (20_000, 15_107), (30_000, 23_282)],
)
def test_b2b_net_from_invoice_ryczalt_12_full_zus(invoice: int, net: int) -> None:
    assert round(b2b_net_from_invoice(invoice)) == net


def test_b2b_beats_uop_at_same_headline_amount() -> None:
    assert b2b_net_from_invoice(20_000) > uop_net_from_gross(20_000)


@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("b2b", "b2b"),
        ("kontrakt B2B", "b2b"),
        ("permanent", "uop"),
        ("umowa o pracę", "uop"),
        ("UoP", "uop"),
        ("mandate_contract", None),
        ("FULL_TIME", None),
        (None, None),
    ],
)
def test_contract_kind(label: str | None, kind: str | None) -> None:
    assert contract_kind(label) == kind


def test_amount_is_gross_reads_the_block_of_the_offers_contract_type() -> None:
    justjoin = {
        "employmentTypes": [{"type": "permanent", "gross": True}, {"type": "b2b", "gross": False}]
    }
    pracuj = {
        "salaries": [
            {"pracujPlName": "kontrakt B2B", "salary": {"salaryKind": {"code": "net"}}},
            {"pracujPlName": "umowa o pracę", "salary": {"salaryKind": {"code": "gross"}}},
        ]
    }

    assert amount_is_gross(justjoin, "b2b") is False
    assert amount_is_gross(justjoin, "permanent") is True
    assert amount_is_gross(pracuj, "umowa o pracę") is True
    assert amount_is_gross({}, "b2b") is None


def test_estimate_uop_gross_range() -> None:
    result = estimate(
        salary_min=15_000,
        salary_max=20_000,
        currency="PLN",
        contract_type="umowa o pracę",
        raw_payload={},
    )

    assert (result.gross_min, result.gross_max) == (15_000, 20_000)
    assert (result.net_min, result.net_max) == (10_017, 12_562)


def test_estimate_uop_quoted_net_is_converted_to_gross() -> None:
    result = estimate(
        salary_min=10_017,
        salary_max=None,
        currency="PLN",
        contract_type="permanent",
        raw_payload={"employmentTypes": [{"type": "permanent", "gross": False}]},
    )

    assert result.net_min == 10_017
    assert result.gross_min == pytest.approx(15_000, abs=2)


def test_estimate_b2b_invoice_with_vat_is_stripped_first() -> None:
    result = estimate(
        salary_min=24_600,
        salary_max=24_600,
        currency="PLN",
        contract_type="b2b",
        raw_payload={"employmentTypes": [{"type": "b2b", "gross": True}]},
    )

    assert result.gross_min == 20_000
    assert result.net_min == 15_107


def test_estimate_treats_small_amounts_as_hourly_rates() -> None:
    result = estimate(
        salary_min=150, salary_max=None, currency="PLN", contract_type="B2B", raw_payload={}
    )

    assert result.gross_min == 150 * 168


@pytest.mark.parametrize(
    ("currency", "contract_type", "salary_min"),
    [("EUR", "b2b", 5_000), ("PLN", "mandate_contract", 10_000), ("PLN", "b2b", None)],
)
def test_estimate_returns_nothing_when_not_estimable(
    currency: str, contract_type: str, salary_min: int | None
) -> None:
    result = estimate(
        salary_min=salary_min,
        salary_max=None,
        currency=currency,
        contract_type=contract_type,
        raw_payload={},
    )

    assert (result.net_min, result.net_max, result.gross_min, result.gross_max) == (
        None,
        None,
        None,
        None,
    )
