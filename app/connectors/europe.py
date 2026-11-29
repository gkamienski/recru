"""Decide whether a job location is inside the target region: the EU-27 plus Switzerland,
Norway and the United Kingdom.

Company career boards (Greenhouse, Lever, Ashby, ...) list a company's jobs worldwide, and
their location data ranges from ISO country codes (Lever, Recruitee) to free text that may be
a bare city ("Paris"), a "City, Region, Country" triple, or a region ("Remote - EU"). This
module turns that into a three-way answer:

- `True`: something in the data names a country, city or region inside the target set.
- `False`: the data names a place, but nothing in it is inside the target set
  ("Remote, US, Georgia", "Nur-Sultan, Kazakhstan").
- `None`: the data says nothing usable ("", "Remote", "Anywhere") -- the caller decides,
  typically by falling back to the company's own country.

Free text is matched whole-word on an accent-stripped, lowercased copy, so "Köln", "Koln" and
"Cologne" all match. Two-letter codes are only trusted as structured codes, never inside free
text ("de" is also a Spanish/French word); the single exception is "UK".
"""

import re
import unicodedata
from collections.abc import Iterable

EU_COUNTRY_CODES = frozenset(
    {
        "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
        "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
    }
)  # fmt: skip
TARGET_COUNTRY_CODES = EU_COUNTRY_CODES | {"CH", "NO", "GB"}

# Country names (English plus common native/alternative spellings), accent-free, lowercase.
_COUNTRY_NAMES: dict[str, str] = {
    "austria": "AT", "osterreich": "AT",
    "belgium": "BE", "belgique": "BE", "belgie": "BE",
    "bulgaria": "BG",
    "croatia": "HR", "hrvatska": "HR",
    "cyprus": "CY",
    "czech republic": "CZ", "czechia": "CZ", "cesko": "CZ",
    "denmark": "DK", "danmark": "DK",
    "estonia": "EE", "eesti": "EE",
    "finland": "FI", "suomi": "FI",
    "france": "FR",
    "germany": "DE", "deutschland": "DE",
    "greece": "GR",
    "hungary": "HU", "magyarorszag": "HU",
    "ireland": "IE",
    "italy": "IT", "italia": "IT",
    "latvia": "LV",
    "lithuania": "LT",
    "luxembourg": "LU",
    "malta": "MT",
    "netherlands": "NL", "the netherlands": "NL", "nederland": "NL", "holland": "NL",
    "poland": "PL", "polska": "PL",
    "portugal": "PT",
    "romania": "RO",
    "slovakia": "SK", "slovensko": "SK",
    "slovenia": "SI", "slovenija": "SI",
    "spain": "ES", "espana": "ES",
    "sweden": "SE", "sverige": "SE",
    "switzerland": "CH", "schweiz": "CH", "suisse": "CH", "svizzera": "CH",
    "norway": "NO", "norge": "NO",
    "united kingdom": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "northern ireland": "GB", "uk": "GB",
}  # fmt: skip

# Regions that are entirely or mostly inside the target set.
_REGION_TERMS = ("europe", "european union", "eu", "emea", "dach", "nordics", "benelux", "cet")

# Capitals and larger tech/business cities, so a bare "Paris" or "Wroclaw" still resolves.
_CITIES: dict[str, str] = {
    "vienna": "AT", "wien": "AT", "graz": "AT", "linz": "AT", "salzburg": "AT", "innsbruck": "AT",
    "brussels": "BE", "bruxelles": "BE", "brussel": "BE", "antwerp": "BE", "antwerpen": "BE",
    "ghent": "BE", "gent": "BE", "leuven": "BE", "liege": "BE",
    "sofia": "BG", "plovdiv": "BG", "varna": "BG",
    "zagreb": "HR", "split": "HR", "rijeka": "HR",
    "nicosia": "CY", "limassol": "CY", "larnaca": "CY",
    "prague": "CZ", "praha": "CZ", "brno": "CZ", "ostrava": "CZ",
    "copenhagen": "DK", "kobenhavn": "DK", "aarhus": "DK", "odense": "DK",
    "tallinn": "EE", "tartu": "EE",
    "helsinki": "FI", "espoo": "FI", "tampere": "FI", "oulu": "FI", "turku": "FI",
    "paris": "FR", "lyon": "FR", "marseille": "FR", "toulouse": "FR", "lille": "FR",
    "nantes": "FR", "bordeaux": "FR", "nice": "FR", "montpellier": "FR", "rennes": "FR",
    "grenoble": "FR", "strasbourg": "FR", "sophia antipolis": "FR",
    "berlin": "DE", "munich": "DE", "munchen": "DE", "hamburg": "DE", "frankfurt": "DE",
    "cologne": "DE", "koln": "DE", "stuttgart": "DE", "dusseldorf": "DE", "leipzig": "DE",
    "dresden": "DE", "hannover": "DE", "nuremberg": "DE", "nurnberg": "DE", "bonn": "DE",
    "karlsruhe": "DE", "mannheim": "DE", "essen": "DE", "dortmund": "DE", "bremen": "DE",
    "aachen": "DE", "heidelberg": "DE", "potsdam": "DE",
    "athens": "GR", "thessaloniki": "GR",
    "budapest": "HU", "debrecen": "HU", "szeged": "HU",
    "dublin": "IE", "cork": "IE", "galway": "IE", "limerick": "IE",
    "rome": "IT", "roma": "IT", "milan": "IT", "milano": "IT", "turin": "IT", "torino": "IT",
    "bologna": "IT", "florence": "IT", "firenze": "IT", "naples": "IT", "napoli": "IT",
    "padua": "IT", "padova": "IT",
    "riga": "LV",
    "vilnius": "LT", "kaunas": "LT",
    "luxembourg city": "LU",
    "valletta": "MT",
    "amsterdam": "NL", "rotterdam": "NL", "the hague": "NL", "den haag": "NL", "utrecht": "NL",
    "eindhoven": "NL", "delft": "NL", "groningen": "NL", "leiden": "NL", "haarlem": "NL",
    "bleiswijk": "NL", "amersfoort": "NL", "nijmegen": "NL",
    "warsaw": "PL", "warszawa": "PL", "krakow": "PL", "cracow": "PL", "wroclaw": "PL",
    "gdansk": "PL", "gdynia": "PL", "sopot": "PL", "poznan": "PL", "lodz": "PL",
    "katowice": "PL", "lublin": "PL", "szczecin": "PL", "bialystok": "PL", "rzeszow": "PL",
    "torun": "PL", "bydgoszcz": "PL", "gliwice": "PL", "olsztyn": "PL", "kielce": "PL",
    "lisbon": "PT", "lisboa": "PT", "porto": "PT", "braga": "PT", "coimbra": "PT",
    "bucharest": "RO", "bucuresti": "RO", "cluj": "RO", "cluj-napoca": "RO", "iasi": "RO",
    "timisoara": "RO", "brasov": "RO",
    "bratislava": "SK", "kosice": "SK",
    "ljubljana": "SI", "maribor": "SI",
    "madrid": "ES", "barcelona": "ES", "valencia": "ES", "seville": "ES", "sevilla": "ES",
    "malaga": "ES", "bilbao": "ES", "zaragoza": "ES",
    "stockholm": "SE", "gothenburg": "SE", "goteborg": "SE", "malmo": "SE", "lund": "SE",
    "uppsala": "SE", "linkoping": "SE",
    "zurich": "CH", "geneva": "CH", "geneve": "CH", "basel": "CH", "bern": "CH",
    "lausanne": "CH", "zug": "CH", "lugano": "CH",
    "oslo": "NO", "bergen": "NO", "trondheim": "NO", "stavanger": "NO",
    "london": "GB", "manchester": "GB", "edinburgh": "GB", "glasgow": "GB", "bristol": "GB",
    "cambridge": "GB", "oxford": "GB", "leeds": "GB", "birmingham": "GB", "belfast": "GB",
    "cardiff": "GB", "liverpool": "GB", "newcastle": "GB", "sheffield": "GB", "reading": "GB",
    "brighton": "GB", "nottingham": "GB",
}  # fmt: skip

# Words that carry no place information on their own.
_NON_PLACE_WORDS = {
    "remote", "anywhere", "worldwide", "global", "hybrid", "on-site", "onsite", "office",
    "home", "based", "flexible", "multiple", "locations", "location", "or", "and", "in",
    "from", "work", "full", "time", "fully", "distributed", "-", "",
}  # fmt: skip

# Countries outside the target set that commonly appear next to an ambiguous city name
# ("Cambridge, Massachusetts, United States"); an explicit country wins over a city match.
_NON_TARGET_COUNTRY_NAMES = (
    "united states", "usa", "u.s.", "canada", "mexico", "brazil", "argentina", "colombia",
    "chile", "india", "china", "japan", "singapore", "australia", "new zealand", "israel",
    "turkey", "turkiye", "ukraine", "serbia", "kazakhstan", "united arab emirates", "uae",
    "south africa", "egypt", "nigeria", "kenya", "philippines", "vietnam", "indonesia",
    "malaysia", "south korea", "hong kong", "taiwan", "georgia", "armenia", "russia",
    "belarus", "moldova", "bosnia", "north macedonia", "albania", "montenegro", "kosovo",
    "iceland", "liechtenstein", "saudi arabia", "qatar", "morocco", "tunisia", "pakistan",
)  # fmt: skip


def _compile(terms: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])") for term in terms]


_TARGET_COUNTRY_PATTERNS = _compile([*_COUNTRY_NAMES, *_REGION_TERMS])
_NON_TARGET_COUNTRY_PATTERNS = _compile(_NON_TARGET_COUNTRY_NAMES)
_TARGET_CITY_PATTERNS = _compile(_CITIES)


# Letters NFKD does not decompose into a base letter + combining mark.
_EXTRA_FOLDS = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE",
                              "ß": "ss", "đ": "d", "Đ": "D", "ı": "i"})  # fmt: skip


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.translate(_EXTRA_FOLDS))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _carries_place_information(text: str) -> bool:
    words = re.split(r"[\s,;/()|]+", text)
    return any(word not in _NON_PLACE_WORDS for word in words)


def code_is_target(code: str | None) -> bool:
    if not code:
        return False
    normalized = code.strip().upper()
    return (normalized if normalized != "UK" else "GB") in TARGET_COUNTRY_CODES


_COUNTRY_CODE_PATTERNS = list(zip(_compile(_COUNTRY_NAMES), _COUNTRY_NAMES.values(), strict=True))
_CITY_CODE_PATTERNS = list(zip(_compile(_CITIES), _CITIES.values(), strict=True))


def target_country_code(texts: Iterable[str | None]) -> str | None:
    """The ISO code of the first target country (by name, then by city) named in free text,
    or None. Used to guess a company's home country from where its jobs are."""
    normalized_texts = [_normalize(text) for text in texts if text and text.strip()]
    for patterns in (_COUNTRY_CODE_PATTERNS, _CITY_CODE_PATTERNS):
        for text in normalized_texts:
            for pattern, code in patterns:
                if pattern.search(text):
                    return code
    return None


def location_in_target(
    texts: Iterable[str | None], codes: Iterable[str | None] = ()
) -> bool | None:
    """True/False/None as described in the module docstring."""
    code_list = [code for code in codes if code and code.strip()]
    if any(code_is_target(code) for code in code_list):
        return True

    normalized_texts = [_normalize(text) for text in texts if text and text.strip()]

    def _any(patterns: list[re.Pattern[str]]) -> bool:
        return any(pattern.search(text) for text in normalized_texts for pattern in patterns)

    # Precedence: an explicit target country/region, then an explicit non-target country,
    # then a target city -- so "Cambridge, Massachusetts, United States" is not mistaken for
    # Cambridge, UK, while "Cambridge, United Kingdom" and a bare "Paris" still resolve.
    if _any(_TARGET_COUNTRY_PATTERNS):
        return True
    if _any(_NON_TARGET_COUNTRY_PATTERNS):
        return False
    if _any(_TARGET_CITY_PATTERNS):
        return True

    if code_list:
        # Structured codes were present and none of them is a target country.
        return False
    if any(_carries_place_information(text) for text in normalized_texts):
        return False
    return None
