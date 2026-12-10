"""The privacy rules: what may never enter the store (section 9 of the design).

The rules are a versioned copy of llm-harness's privacy rules (PRIV001 to
PRIV007, Apache-2.0; see `rules/LICENSE.llm-harness` and NOTICE), so memlane
needs no llm-harness checkout (review R9). This module is a Python port of the
parts of llm-harness that decide whether a rule fires:

- `normalize_for_scan` folds text the way a model reads it (`src/scan.ts`);
- `luhn` and `iban_mod97` are the checksums a regex cannot make (`src/validators.ts`);
- `Rule.first_match` judges every match on its own against `except` and
  `validate` (`src/rules.ts` `acceptedMatch`).

Patterns are compiled with `re.ASCII`, because JavaScript's `\\d`, `\\w` and `\\b`
without the `u` flag are ASCII; the text is NFKC-folded first, so full-width
digits still match. A hit is reported by rule id and line number, never by text.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

RULES_FILE = "privacy-rules.v1.json"

_ROUTE_MARKER = re.compile(r"\[\[(local|grok|cloud|claude|auto)\]\]", re.IGNORECASE)
_INVISIBLE = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_DASHES = re.compile("[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")

# IBAN length per country, from the SWIFT IBAN registry (as llm-harness `IBAN_LENGTHS`).
IBAN_LENGTHS = {
    "AD": 24,
    "AE": 23,
    "AL": 28,
    "AT": 20,
    "AZ": 28,
    "BA": 20,
    "BE": 16,
    "BG": 22,
    "BH": 22,
    "BR": 29,
    "BY": 28,
    "CH": 21,
    "CR": 22,
    "CY": 28,
    "CZ": 24,
    "DE": 22,
    "DK": 18,
    "DO": 28,
    "EE": 20,
    "EG": 29,
    "ES": 24,
    "FI": 18,
    "FO": 18,
    "FR": 27,
    "GB": 22,
    "GE": 22,
    "GI": 23,
    "GL": 18,
    "GR": 27,
    "GT": 28,
    "HR": 21,
    "HU": 28,
    "IE": 22,
    "IL": 23,
    "IQ": 23,
    "IS": 26,
    "IT": 27,
    "JO": 30,
    "KW": 30,
    "KZ": 20,
    "LB": 28,
    "LC": 32,
    "LI": 21,
    "LT": 20,
    "LU": 20,
    "LV": 21,
    "MC": 27,
    "MD": 24,
    "ME": 22,
    "MK": 19,
    "MR": 27,
    "MT": 31,
    "MU": 30,
    "NL": 18,
    "NO": 15,
    "PK": 24,
    "PL": 28,
    "PS": 29,
    "PT": 25,
    "QA": 29,
    "RO": 24,
    "RS": 22,
    "SA": 24,
    "SC": 31,
    "SE": 24,
    "SI": 19,
    "SK": 24,
    "SM": 27,
    "ST": 25,
    "SV": 28,
    "TL": 23,
    "TN": 24,
    "TR": 26,
    "UA": 29,
    "VA": 22,
    "VG": 24,
    "XK": 20,
}


def normalize_for_scan(text: str) -> str:
    """Route markers out, NFKC, invisible characters out, dashes to "-". Only for matching."""
    text = _ROUTE_MARKER.sub("", text)
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text)
    return _DASHES.sub("-", text)


def _compact(text: str) -> str:
    return text.replace(" ", "").replace("-", "")


def luhn(text: str) -> bool:
    """Payment card: 13 to 19 ASCII digits whose Luhn sum is a multiple of ten."""
    number = _compact(text)
    if not 13 <= len(number) <= 19 or not re.fullmatch(r"[0-9]+", number):
        return False
    total = 0
    for i, ch in enumerate(reversed(number)):
        digit = ord(ch) - 48
        if i % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def iban_mod97(text: str) -> bool:
    """IBAN: a known country, that country's length, and ISO 7064 mod 97-10 equal to 1."""
    iban = _compact(text)
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]+", iban):
        return False
    if IBAN_LENGTHS.get(iban[:2]) != len(iban):
        return False
    remainder = 0
    for ch in iban[4:] + iban[:4]:
        code = ord(ch)
        if code <= 57:
            remainder = (remainder * 10 + (code - 48)) % 97
        else:
            remainder = (remainder * 100 + (code - 55)) % 97
    return remainder == 1


VALIDATORS: dict[str, Callable[[str], bool]] = {"luhn": luhn, "iban-mod97": iban_mod97}


def _compile(pattern: str) -> re.Pattern[str]:
    flags = re.ASCII
    while pattern.startswith("(?i)"):
        pattern = pattern[4:]
        flags |= re.IGNORECASE
    return re.compile(pattern, flags)


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    category: str
    patterns: tuple[re.Pattern[str], ...]
    excepts: tuple[re.Pattern[str], ...] = ()
    validate: Callable[[str], bool] | None = None
    fixtures: dict[str, list[str]] = field(default_factory=dict, compare=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Rule:
        name = raw.get("validate")
        if name is not None and name not in VALIDATORS:
            raise ValueError(f"rule {raw.get('id')}: unknown validator {name!r}")
        return cls(
            id=str(raw["id"]),
            title=str(raw.get("title", "")),
            category=str(raw.get("category", "")),
            patterns=tuple(_compile(p) for p in raw["patterns"]),
            # An exception counts only when it is the whole match.
            excepts=tuple(_compile(e) for e in raw.get("except", [])),
            validate=VALIDATORS[name] if name else None,
            fixtures={k: list(v) for k, v in (raw.get("fixtures") or {}).items()},
        )

    def first_match(self, folded: str) -> str | None:
        """The first match that counts on already-folded text, or None."""
        judges_each = bool(self.excepts) or self.validate is not None
        for pattern in self.patterns:
            if not judges_each:
                found = pattern.search(folded)
                if found:
                    return found.group(0)
                continue
            for found in pattern.finditer(folded):
                text = found.group(0)
                if self.validate is not None and not self.validate(text):
                    continue
                if any(e.fullmatch(text) for e in self.excepts):
                    continue
                return text
        return None

    def fires(self, text: str) -> bool:
        return self.first_match(normalize_for_scan(text)) is not None


def privacy_rules_of(ruleset: dict[str, Any]) -> list[dict[str, Any]]:
    """The privacy rules of an llm-harness ruleset, without their rationale (what is vendored)."""
    return [
        {k: v for k, v in rule.items() if k != "rationale"}
        for rule in ruleset.get("rules", [])
        if rule.get("kind") == "privacy"
    ]


def vendored_ruleset() -> dict[str, Any]:
    text = resources.files("memlane.rules").joinpath(RULES_FILE).read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def load_rules(extra: Iterable[dict[str, Any]] = ()) -> list[Rule]:
    """The vendored rules plus a user's own (from `[[scan.rules]]` in config.toml)."""
    rules = [Rule.from_dict(r) for r in vendored_ruleset()["rules"]]
    for raw in extra:
        rules.append(Rule.from_dict({"category": "user", **raw}))
    return rules


@dataclass(frozen=True)
class Hit:
    rule_id: str
    category: str
    line: int  # 1-based


def scan_text(text: str, rules: list[Rule]) -> list[Hit]:
    """Every (rule, line) that fires. Lines are judged one by one so a hit can be located."""
    hits: list[Hit] = []
    for number, line in enumerate(text.splitlines(), start=1):
        folded = normalize_for_scan(line)
        for rule in rules:
            if rule.first_match(folded) is not None:
                hits.append(Hit(rule.id, rule.category, number))
    # PRIV001's long-base64 pattern and multi-line payloads: also judge the whole text once.
    if not hits:
        folded = normalize_for_scan(text)
        for rule in rules:
            if rule.first_match(folded) is not None:
                hits.append(Hit(rule.id, rule.category, 0))
    return hits
