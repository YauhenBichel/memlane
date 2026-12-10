"""The vendored privacy rules behave as in llm-harness: every fixture, both ways."""

from __future__ import annotations

import pytest

from memlane.privacy import (
    iban_mod97,
    load_rules,
    luhn,
    normalize_for_scan,
    privacy_rules_of,
    scan_text,
    vendored_ruleset,
)

RULES = load_rules()
CASES = [(r.id, kind, text) for r in RULES for kind in ("fail", "pass") for text in r.fixtures.get(kind, [])]


def test_all_seven_privacy_rules_are_vendored() -> None:
    assert [r.id for r in RULES] == [f"PRIV00{i}" for i in range(1, 8)]
    meta = vendored_ruleset()
    assert meta["source_version"] and meta["source_commit"]
    assert all("rationale" not in r for r in meta["rules"])


@pytest.mark.parametrize(("rule_id", "kind", "text"), CASES)
def test_fixture(rule_id: str, kind: str, text: str) -> None:
    rule = next(r for r in RULES if r.id == rule_id)
    assert rule.fires(text) is (kind == "fail")


def test_luhn_and_iban() -> None:
    assert luhn("4000 1234 5678 9017")  # privacy-guard: allow
    assert not luhn("4000 1234 5678 9018")
    assert not luhn("12")
    assert iban_mod97("GB82 WEST 1234 5698 7654 32")  # privacy-guard: allow
    assert not iban_mod97("GB82 WEST 1234 5698 7654 33")
    assert not iban_mod97("XX82WEST12345698765432")


def test_normalize_folds_what_a_model_reads() -> None:
    assert normalize_for_scan("９８") == "98"
    assert normalize_for_scan("a​b") == "ab"
    assert normalize_for_scan("a–b") == "a-b"
    assert normalize_for_scan("[[cloud]]x") == "x"


def test_scan_text_reports_rule_and_line_only() -> None:
    hits = scan_text("fine\nDB_PASSWORD=hunter2correcthorsebattery\n", RULES)  # privacy-guard: allow
    assert [(h.rule_id, h.line) for h in hits] == [("PRIV004", 2)]
    assert scan_text("nothing to see here", RULES) == []


def test_user_rules_are_added() -> None:
    rules = load_rules([{"id": "USR001", "patterns": ["(?i)project bluebird"]}])
    assert scan_text("about Project Bluebird", rules)[0].rule_id == "USR001"


def test_unknown_validator_fails_loudly() -> None:
    with pytest.raises(ValueError):
        load_rules([{"id": "X", "patterns": ["x"], "validate": "nope"}])


def test_privacy_rules_of_drops_rationale_and_other_kinds() -> None:
    raw = {
        "rules": [
            {"id": "A", "kind": "privacy", "rationale": "r", "patterns": []},
            {"id": "B", "kind": "escalate", "patterns": []},
        ]
    }
    assert privacy_rules_of(raw) == [{"id": "A", "kind": "privacy", "patterns": []}]
