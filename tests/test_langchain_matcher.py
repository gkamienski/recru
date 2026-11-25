import httpx
import pytest
from app.connectors.solid_jobs import SolidJobsConnector
from app.llm.matcher import (
    DIMENSION_WEIGHTS,
    MatcherError,
    _cap_score_for_deal_breaker,
    _deal_breaker_hit,
    _MatcherOutput,
    _missing_hard_skills,
    _build_messages,
    _title_exclusion_hit,
    _weighted_total,
    is_langchain_source,
    payload_skill_text,
    score_offer_with_langchain,
    with_listing_skills,
)
from app.schemas.offer import Offer
from app.schemas.profile import Profile, Skill
from langchain_core.messages import BaseMessage


def _hard_skill(name: str) -> Skill:
    return Skill(name=name, hard=True)


_STRONG_OUTPUT_KWARGS = {
    "skill_match": 0.95,
    "salary_fit": 0.9,
    "seniority_fit": 0.9,
    "work_mode_location": 0.9,
    "contract_type": 0.9,
    "red_flags": 0.95,
    "rationale": (
        "skill match (30%): strong overlap. salary fit (25%): within target. "
        "seniority fit (15%): matches. work mode/location (15%): remote as preferred. "
        "contract type (10%): B2B as preferred. red flags (5%): none found."
    ),
}

_LOW_OUTPUT_KWARGS = {
    "skill_match": 0.1,
    "salary_fit": 0.1,
    "seniority_fit": 0.1,
    "work_mode_location": 0.1,
    "contract_type": 0.1,
    "red_flags": 0.1,
    "rationale": "Poor fit across every dimension.",
}

_MODERATELY_LOW_OUTPUT_KWARGS = {
    "skill_match": 0.15,
    "salary_fit": 0.15,
    "seniority_fit": 0.15,
    "work_mode_location": 0.15,
    "contract_type": 0.15,
    "red_flags": 0.15,
    "rationale": "Weak fit across every dimension.",
}


def _profile(**overrides: object) -> Profile:
    defaults: dict[str, object] = {
        "salary_min": 15000,
        "salary_target": 20000,
        "deal_breakers": [],
    }
    defaults.update(overrides)
    return Profile(**defaults)


def _offer(**overrides: object) -> Offer:
    defaults: dict[str, object] = {
        "source_id": 1,
        "title": "Senior Backend Engineer",
        "company": "Acme",
        "description": "A great remote B2B role.",
        "contract_type": "B2B",
        "location": "Warsaw",
    }
    defaults.update(overrides)
    return Offer(**defaults)


class _FakeChain:
    def __init__(self, output: _MatcherOutput) -> None:
        self._output = output

    async def ainvoke(self, messages: list[BaseMessage]) -> _MatcherOutput:
        return self._output


class _FailingChain:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def ainvoke(self, messages: list[BaseMessage]) -> _MatcherOutput:
        raise self._exc


@pytest.mark.asyncio
async def test_score_offer_with_langchain_produces_valid_match_score_with_langchain_engine() -> (
    None
):
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=_profile(),
        offer=_offer(),
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.engine == "langchain"
    assert 0 <= score.score_percent <= 100
    assert set(score.dimensions) == set(DIMENSION_WEIGHTS)


@pytest.mark.asyncio
async def test_score_offer_with_langchain_computes_score_percent_from_weighted_total() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=_profile(),
        offer=_offer(),
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent == round(
        _weighted_total(_MatcherOutput(**_STRONG_OUTPUT_KWARGS)) * 100
    )


@pytest.mark.asyncio
async def test_score_offer_with_langchain_caps_score_at_40_when_deal_breaker_matched() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)
    profile = _profile(deal_breakers=["on-site only"])
    offer = _offer(description="This is an On-Site Only role, no exceptions.")

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent == 40
    assert "on-site only" in score.rationale.lower()


@pytest.mark.asyncio
async def test_score_offer_with_langchain_deal_breaker_cap_leaves_already_low_score_unchanged() -> (
    None
):
    output = _MatcherOutput(**_MODERATELY_LOW_OUTPUT_KWARGS)
    profile = _profile(deal_breakers=["on-site only"])
    offer = _offer(description="This is an On-Site Only role, no exceptions.")

    uncapped = round(_weighted_total(_MatcherOutput(**_MODERATELY_LOW_OUTPUT_KWARGS)) * 100)
    assert uncapped < 40

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent == uncapped


@pytest.mark.asyncio
async def test_score_offer_with_langchain_no_deal_breaker_high_fit_scores_well() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=_profile(),
        offer=_offer(),
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent >= 70


@pytest.mark.asyncio
async def test_score_offer_with_langchain_low_fit_scores_poorly() -> None:
    output = _MatcherOutput(**_LOW_OUTPUT_KWARGS)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=_profile(),
        offer=_offer(),
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent <= 40


@pytest.mark.asyncio
async def test_score_offer_with_langchain_missing_salary_scores_conservatively() -> None:
    output = _MatcherOutput(**{**_STRONG_OUTPUT_KWARGS, "salary_fit": 0.95})
    profile = _profile(salary_min=None, salary_target=None)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=_offer(),
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.dimensions["salary_fit"] <= 0.5
    assert "salary" in score.rationale.lower()


@pytest.mark.asyncio
async def test_score_offer_with_langchain_wraps_llm_connection_failure() -> None:
    with pytest.raises(MatcherError):
        await score_offer_with_langchain(
            offer_id=1,
            profile_id=2,
            profile=_profile(),
            offer=_offer(),
            chain_factory=lambda: _FailingChain(httpx.HTTPError("connection refused")),
        )


@pytest.mark.asyncio
async def test_score_offer_with_langchain_wraps_unexpected_failure() -> None:
    with pytest.raises(MatcherError):
        await score_offer_with_langchain(
            offer_id=1,
            profile_id=2,
            profile=_profile(),
            offer=_offer(),
            chain_factory=lambda: _FailingChain(RuntimeError("something broke")),
        )


@pytest.mark.parametrize("dimension", list(DIMENSION_WEIGHTS))
def test_matcher_output_clamps_above_range_dimension_instead_of_raising(dimension: str) -> None:
    kwargs = {**_STRONG_OUTPUT_KWARGS, dimension: 1.2}

    output = _MatcherOutput(**kwargs)

    assert getattr(output, dimension) == 1.0


@pytest.mark.parametrize("dimension", list(DIMENSION_WEIGHTS))
def test_matcher_output_clamps_below_range_dimension_instead_of_raising(dimension: str) -> None:
    kwargs = {**_STRONG_OUTPUT_KWARGS, dimension: -0.3}

    output = _MatcherOutput(**kwargs)

    assert getattr(output, dimension) == 0.0


def test_weighted_total_matches_manual_calculation() -> None:
    output = _MatcherOutput(
        skill_match=0.8,
        salary_fit=0.6,
        seniority_fit=1.0,
        work_mode_location=0.4,
        contract_type=0.2,
        red_flags=1.0,
        rationale="irrelevant",
    )

    expected = 0.8 * 0.30 + 0.6 * 0.25 + 1.0 * 0.15 + 0.4 * 0.15 + 0.2 * 0.10 + 1.0 * 0.05

    assert _weighted_total(output) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_score_offer_with_langchain_rejects_unknown_grade_scale_kwarg() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)

    with pytest.raises(TypeError):
        await score_offer_with_langchain(
            offer_id=1,
            profile_id=2,
            profile=_profile(),
            offer=_offer(),
            chain_factory=lambda: _FakeChain(output),
            grade_scale=object(),  # type: ignore[call-arg]
        )


@pytest.mark.parametrize(
    ("score_percent", "expected"),
    [(10, 10), (39, 39), (40, 40), (60, 40), (92, 40)],
)
def test_cap_score_for_deal_breaker_only_lowers_never_raises(
    score_percent: int, expected: int
) -> None:
    assert _cap_score_for_deal_breaker(score_percent) == expected


def test_deal_breaker_word_boundary_avoids_java_javascript_false_positive() -> None:
    profile = _profile(deal_breakers=["Java"])
    offer = _offer(description="We use JavaScript and TypeScript extensively.")

    assert _deal_breaker_hit(profile, offer) is None


def test_deal_breaker_matches_punctuation_variants() -> None:
    profile = _profile(deal_breakers=["on-site only"])

    assert _deal_breaker_hit(profile, _offer(description="This is onsite only.")) == "on-site only"
    assert _deal_breaker_hit(profile, _offer(description="This is on site only.")) == "on-site only"


@pytest.mark.parametrize(
    ("connector", "expected"),
    [
        ("justjoinit", True),
        ("nofluffjobs", True),
        ("solid_jobs", True),
        ("unknown-connector", False),
        (None, False),
    ],
)
def test_is_langchain_source_true_for_all_three_connectors_false_for_unknown(
    connector: str | None, expected: bool
) -> None:
    assert is_langchain_source(connector) is expected


@pytest.mark.asyncio
async def test_score_offer_with_langchain_handles_solid_jobs_offer_missing_optional_fields() -> (
    None
):
    raw = {"title": "Backend Engineer", "company": "Acme"}
    mapped_fields = SolidJobsConnector(campaign="recruflow").map_offer(1, raw)
    offer = Offer(**mapped_fields)

    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=_profile(),
        offer=offer,
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.engine == "langchain"
    assert set(score.dimensions) == set(DIMENSION_WEIGHTS)


def test_dimension_weights_sum_to_one() -> None:
    assert sum(DIMENSION_WEIGHTS.values()) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_score_offer_with_langchain_no_cap_when_hard_skill_present_in_offer_text() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)
    profile = _profile(skills=[_hard_skill("Python")])
    offer = _offer(description="Backend role, Python and Django required.")

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent == round(
        _weighted_total(_MatcherOutput(**_STRONG_OUTPUT_KWARGS)) * 100
    )


@pytest.mark.asyncio
async def test_score_offer_with_langchain_scores_zero_without_llm_when_hard_skill_missing() -> None:
    profile = _profile(skills=[_hard_skill("Python")])
    offer = _offer(
        title="Senior Java Engineer",
        description="A great Java role.",
        company="Java Shop",
    )

    # A failing chain proves the LLM is never called: invoking it would raise MatcherError.
    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FailingChain(RuntimeError("LLM must not be called")),
    )

    assert score.score_percent == 0
    assert score.dimensions == {dim: 0.0 for dim in DIMENSION_WEIGHTS}
    assert "python" in score.rationale.lower()
    assert "without llm" in score.rationale.lower()


@pytest.mark.parametrize(
    ("skill", "text"),
    [
        ("C#", "Senior C# Developer"),
        ("C#", "Stack: C#/.NET, SQL Server"),
        (".NET", "We use .NET 8 and Azure"),
        (".NET", "ASP.NET Core backend"),
        ("C++", "Embedded C++ engineer"),
        ("Node.js", "Backend in Node.js"),
    ],
)
def test_missing_hard_skills_matches_terms_with_symbol_edges(skill: str, text: str) -> None:
    profile = _profile(skills=[_hard_skill(skill)])

    assert _missing_hard_skills(profile, _offer(title=text, description=None)) is False


def test_missing_hard_skills_symbol_edged_term_still_absent_when_not_mentioned() -> None:
    profile = _profile(skills=[_hard_skill("C#"), _hard_skill(".NET")])
    offer = _offer(title="Project Manager", description="Lead delivery of a Java platform.")

    assert _missing_hard_skills(profile, offer) is True


def test_deal_breaker_matches_term_with_symbol_edge() -> None:
    profile = _profile(deal_breakers=["C++"])

    assert _deal_breaker_hit(profile, _offer(description="Legacy C++ codebase.")) == "C++"


def test_missing_hard_skills_true_when_none_of_multiple_skills_present() -> None:
    profile = _profile(skills=[_hard_skill("Python"), _hard_skill("Go")])
    offer = _offer(description="A great Java role using Kotlin and Scala.")

    assert _missing_hard_skills(profile, offer) is True


def test_missing_hard_skills_false_when_at_least_one_of_multiple_present() -> None:
    profile = _profile(skills=[_hard_skill("Python"), _hard_skill("Go")])
    offer = _offer(description="A great Go role.")

    assert _missing_hard_skills(profile, offer) is False


def test_missing_hard_skills_false_when_no_skill_flagged_hard() -> None:
    profile = _profile(skills=[Skill(name="Python", hard=False)])
    offer = _offer(description="A great Java role.")

    assert _missing_hard_skills(profile, offer) is False


def test_missing_hard_skills_false_when_skills_empty() -> None:
    profile = _profile(skills=[])
    offer = _offer(description="A great Java role.")

    assert _missing_hard_skills(profile, offer) is False


def test_missing_hard_skills_word_boundary_avoids_java_javascript_false_positive() -> None:
    profile = _profile(skills=[_hard_skill("Java")])
    offer = _offer(description="We use JavaScript and TypeScript extensively.")

    assert _missing_hard_skills(profile, offer) is True


def test_missing_hard_skills_matches_punctuation_variants() -> None:
    profile = _profile(skills=[_hard_skill("on-site")])

    assert _missing_hard_skills(profile, _offer(description="This is onsite work.")) is False
    assert _missing_hard_skills(profile, _offer(description="This is on-site work.")) is False
    assert _missing_hard_skills(profile, _offer(description="This is on site work.")) is False


def test_missing_hard_skills_skips_skill_name_that_tokenizes_to_nothing() -> None:
    # Skill.name has min_length=1, so this uses a separator-only name ("-") that passes
    # that constraint but tokenizes to an empty list, exercising _tokenize's "if not
    # tokens: continue" branch rather than an empty string.
    profile = _profile(skills=[_hard_skill("-"), _hard_skill("Python")])
    offer = _offer(description="A great Java role using Kotlin and Scala.")

    assert _missing_hard_skills(profile, offer) is True


@pytest.mark.asyncio
async def test_score_offer_with_langchain_hard_skill_miss_short_circuits_deal_breaker() -> None:
    profile = _profile(deal_breakers=["on-site only"], skills=[_hard_skill("Python")])
    offer = _offer(description="This is an On-Site Only Java role, no exceptions.")

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FailingChain(RuntimeError("LLM must not be called")),
    )

    assert score.score_percent == 0
    assert "python" in score.rationale.lower()


@pytest.mark.asyncio
async def test_score_offer_with_langchain_scores_zero_without_llm_for_excluded_title() -> None:
    profile = _profile(title_exclusions=["Project Manager"], skills=[_hard_skill("C#")])
    offer = _offer(title="Project Manager (C# team)", description="Lead a C# team.")

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FailingChain(RuntimeError("LLM must not be called")),
    )

    assert score.score_percent == 0
    assert "project manager" in score.rationale.lower()


def test_title_exclusion_ignores_description() -> None:
    profile = _profile(title_exclusions=["Project Manager"])
    offer = _offer(
        title="Senior .NET Developer", description="You'll work with our Project Manager."
    )

    assert _title_exclusion_hit(profile, offer) is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("QA Engineer", "QA"),
        ("Senior QA Automation Engineer (C#)", "QA"),
        ("Manual Tester", "Tester"),
        ("Senior .NET Developer", None),
        ("QAnon researcher", None),
    ],
)
def test_title_exclusion_matches_whole_words_only(title: str, expected: str | None) -> None:
    profile = _profile(title_exclusions=["QA", "Tester"])

    assert _title_exclusion_hit(profile, _offer(title=title)) == expected


@pytest.mark.asyncio
async def test_offer_without_description_skips_hard_skill_filter_and_reaches_llm() -> None:
    output = _MatcherOutput(**_STRONG_OUTPUT_KWARGS)
    profile = _profile(skills=[_hard_skill("C#")])
    offer = _offer(title="Backend Engineer", description=None)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FakeChain(output),
    )

    assert score.score_percent > 0
    assert "without llm" not in score.rationale.lower()


@pytest.mark.asyncio
async def test_offer_without_description_still_honours_title_exclusions() -> None:
    profile = _profile(title_exclusions=["Project Manager"], skills=[_hard_skill("C#")])
    offer = _offer(title="Project Manager", description=None)

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FailingChain(RuntimeError("LLM must not be called")),
    )

    assert score.score_percent == 0


def test_build_messages_flags_missing_description() -> None:
    profile = _profile()

    without = _build_messages(profile, _offer(description=None))[1].content
    with_description = _build_messages(profile, _offer(description="Real text"))[1].content

    assert "no job description" in str(without)
    assert "no job description" not in str(with_description)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"requiredSkills": [{"name": "C#", "level": 4}, {"name": ".NET"}]}, "C#, .NET"),
        ({"requiredSkills": ["C#", "Azure"], "niceToHaveSkills": ["Docker"]}, "C#, Azure, Docker"),
        (
            {"technology": "c#", "tiles": {"values": [{"value": "C#", "type": "requirement"}]}},
            "c#, C#, requirement",
        ),
        ({"title": "Backend Engineer", "url": "https://x"}, None),
        ({"skills": ["https://example.com/logo.png"]}, None),
    ],
)
def test_payload_skill_text(payload: dict[str, object], expected: str | None) -> None:
    assert payload_skill_text(payload) == expected


def test_with_listing_skills_fills_only_missing_descriptions() -> None:
    payload = {"requiredSkills": ["C#", ".NET"]}

    filled = with_listing_skills(_offer(description=None), payload)
    untouched = with_listing_skills(_offer(description="Real text"), payload)
    no_skills = with_listing_skills(_offer(description=None), {"title": "x"})

    assert filled.description == "Skills listed by the source: C#, .NET"
    assert untouched.description == "Real text"
    assert no_skills.description is None


@pytest.mark.asyncio
async def test_listing_skills_let_hard_skill_filter_reject_other_stacks() -> None:
    profile = _profile(skills=[_hard_skill("C#")])
    offer = with_listing_skills(
        _offer(title="Backend Engineer", description=None), {"requiredSkills": ["Java"]}
    )

    score = await score_offer_with_langchain(
        offer_id=1,
        profile_id=2,
        profile=profile,
        offer=offer,
        chain_factory=lambda: _FailingChain(RuntimeError("LLM must not be called")),
    )

    assert score.score_percent == 0
