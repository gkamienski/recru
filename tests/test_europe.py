import pytest
from app.connectors.europe import (
    TARGET_COUNTRY_CODES,
    code_is_target,
    location_in_target,
    target_country_code,
)


@pytest.mark.parametrize(
    ("texts", "codes", "expected"),
    [
        (["Paris"], [], True),
        (["Bleiswijk, South Holland, Netherlands"], [], True),
        (["Remote - European Union"], [], True),
        (["Remote (EU)"], [], True),
        (["Cambridge, United Kingdom"], [], True),
        (["Wrocław"], [], True),
        (["Köln"], [], True),
        (["Zürich"], [], True),
        (["London"], ["US"], True),
        ([], ["fr"], True),
        (["Remote, US, Georgia"], [], False),
        (["Nur-Sultan, Kazakhstan"], [], False),
        (["Cambridge, Massachusetts, United States"], [], False),
        (["New York, NY"], [], False),
        (["Tbilisi, Georgia"], [], False),
        ([], ["US"], False),
        (["Remote"], [], None),
        (["Anywhere"], [], None),
        ([""], [], None),
        ([None], [], None),
    ],
)
def test_location_in_target(
    texts: list[str | None], codes: list[str | None], expected: bool | None
) -> None:
    assert location_in_target(texts, codes) is expected


def test_target_set_is_eu27_plus_switzerland_norway_uk() -> None:
    assert len(TARGET_COUNTRY_CODES) == 30
    assert {"CH", "NO", "GB"} <= TARGET_COUNTRY_CODES
    assert "IS" not in TARGET_COUNTRY_CODES


@pytest.mark.parametrize(
    ("code", "expected"), [("PL", True), ("uk", True), ("GB", True), ("US", False), (None, False)]
)
def test_code_is_target(code: str | None, expected: bool) -> None:
    assert code_is_target(code) is expected


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (["Kraków, Poland"], "PL"),
        (["Wrocław"], "PL"),
        (["Remote"], None),
        (["New York, NY"], None),
        ([None, "Berlin, Remote"], "DE"),
        (["Paris, France", "Germany"], "FR"),
    ],
)
def test_target_country_code(texts: list[str | None], expected: str | None) -> None:
    assert target_country_code(texts) == expected
