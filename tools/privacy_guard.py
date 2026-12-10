#!/usr/bin/env python3
"""Refuse to commit anything that looks like a real person's facts.

memlane is public and its whole job is handling private facts, so every fixture,
example and doc in this repository is made up. This guard keeps it that way.

    python tools/privacy_guard.py --staged          # pre-commit hook: the lines being added
    python tools/privacy_guard.py --all             # CI: every tracked file
    python tools/privacy_guard.py --message FILE    # commit-msg hook

It refuses, by file, line and check id (never by quoting the text):

- HOME001  an absolute home path with a real-looking user name (`/Users/<name>/`,
           `/home/<name>/`) or Claude Code's encoded form (`-Users-<name>-`);
           placeholder names such as `alice` or `you` are fine;
- PRIV0xx  memlane's own privacy rules (secrets, patient data, e-mail, IBAN, card);
- TERM001  a term from a private list kept outside the repository (a maintainer's
           real name, e-mail, employer...): `$MEMLANE_GUARD_TERMS`, default
           `~/.config/memlane-dev/guard-terms.txt`, one term per line, compared
           case-insensitively. A line `authorship-ok: <term>` allows that term only
           in the authorship files (LICENSE, pyproject.toml, plugin manifests);
- FACT001  a line whose hash is in a private fact-hash list (`$MEMLANE_GUARD_HASHES`,
           default `~/.config/memlane-dev/fact-lines.sha256`), as written by
           `memlane migrate --plan` from your own auto-memory.

A line with the marker `privacy-guard: allow` skips HOME001 and PRIV0xx (synthetic
test data); TERM001 and FACT001 are never skipped. The vendored rules file is
exempt from PRIV0xx, since its fixtures are the rules' own synthetic test cases.

Enable the hooks once per clone: `git config core.hooksPath .githooks`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from memlane.privacy import load_rules, normalize_for_scan  # noqa: E402

ALLOW_MARKER = "privacy-guard: allow"
AUTHORSHIP_FILES = {
    "LICENSE",
    "NOTICE",
    "pyproject.toml",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
}
PRIV_EXEMPT_FILES = {"src/memlane/rules/privacy-rules.v1.json", "src/memlane/rules/LICENSE.llm-harness"}
# Names that are obviously not a person's account.
PLACEHOLDERS = {
    "alice",
    "bob",
    "carol",
    "dave",
    "eve",
    "you",
    "me",
    "user",
    "username",
    "name",
    "runner",
    "example",
    "someone",
    "dev",
    "test",
    "jane",
    "john",
    "shared",
    "<you>",
    "<user>",
    "<name>",
    "$user",
    "${user}",
    "...",
    "x",
}
HOME_PATH = re.compile(r"(?:/Users/|/home/)([^/\s'\"`)\]]+)")  # privacy-guard: allow
ENCODED_HOME = re.compile(r"-(?:Users|home)-([A-Za-z0-9._]+)-")
MIN_FACT_LINE = 24


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    check: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.check}"


def _config_path(env: str, name: str) -> Path:
    if os.environ.get(env):
        return Path(os.environ[env]).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "memlane-dev" / name


def load_terms() -> tuple[list[str], set[str]]:
    """(terms refused everywhere, terms allowed in authorship files)."""
    path = _config_path("MEMLANE_GUARD_TERMS", "guard-terms.txt")
    terms: list[str] = []
    authorship_ok: set[str] = set()
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("authorship-ok:"):
                term = line.split(":", 1)[1].strip().lower()
                authorship_ok.add(term)
            else:
                term = line.lower()
            terms.append(term)
    return terms, authorship_ok


def normalize_fact_line(line: str) -> str:
    return " ".join(line.split()).lower().strip(" -*>#`")


def fact_line_hash(line: str) -> str | None:
    norm = normalize_fact_line(line)
    if len(norm) < MIN_FACT_LINE:
        return None
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def load_hashes() -> set[str]:
    path = _config_path("MEMLANE_GUARD_HASHES", "fact-lines.sha256")
    if not path.is_file():
        return set()
    return {h.strip() for h in path.read_text(encoding="utf-8").split() if len(h.strip()) == 64}


class Guard:
    def __init__(self, terms: list[str], authorship_ok: set[str], hashes: set[str]) -> None:
        self.terms = terms
        self.authorship_ok = authorship_ok
        self.hashes = hashes
        self.rules = load_rules()

    def check_line(self, path: str, number: int, line: str) -> list[Finding]:
        found: list[Finding] = []
        lowered = line.lower()
        for term in self.terms:
            if term in lowered and not (path in AUTHORSHIP_FILES and term in self.authorship_ok):
                found.append(Finding(path, number, "TERM001"))
                break
        digest = fact_line_hash(line)
        if digest is not None and digest in self.hashes:
            found.append(Finding(path, number, "FACT001"))
        if ALLOW_MARKER in line:
            return found
        for match in list(HOME_PATH.finditer(line)) + list(ENCODED_HOME.finditer(line)):
            if match.group(1).lower() not in PLACEHOLDERS:
                found.append(Finding(path, number, "HOME001"))
                break
        if path not in PRIV_EXEMPT_FILES:
            folded = normalize_for_scan(line)
            for rule in self.rules:
                if rule.first_match(folded) is not None:
                    found.append(Finding(path, number, rule.id))
        return found

    def check_text(self, path: str, text: str) -> list[Finding]:
        out: list[Finding] = []
        for number, line in enumerate(text.splitlines(), start=1):
            out.extend(self.check_line(path, number, line))
        return out


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


def staged_lines() -> list[tuple[str, int, str]]:
    """(path, new line number, text) of every line the staged diff adds."""
    diff = _git("diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMR")
    out: list[tuple[str, int, str]] = []
    path = ""
    number = 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            number = int(m.group(1)) if m else 0
        elif line.startswith("+") and path:
            out.append((path, number, line[1:]))
            number += 1
    return out


def tracked_files() -> list[str]:
    return [p for p in _git("ls-files", "-z").split("\0") if p]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refuse real personal data in this repository.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="check the lines the staged diff adds")
    mode.add_argument("--all", action="store_true", help="check every tracked file")
    mode.add_argument("--message", metavar="FILE", help="check a commit message file")
    args = parser.parse_args(argv)

    terms, authorship_ok = load_terms()
    guard = Guard(terms, authorship_ok, load_hashes())
    findings: list[Finding] = []
    if args.staged:
        for path, number, text in staged_lines():
            findings.extend(guard.check_line(path, number, text))
    elif args.all:
        for path in tracked_files():
            file = ROOT / path
            if not file.is_file():
                continue
            try:
                text = file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue  # binary files: nothing here is binary on purpose
            findings.extend(guard.check_text(path, text))
    else:
        text = Path(args.message).read_text(encoding="utf-8")
        body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        findings.extend(guard.check_text("<commit message>", body))

    for f in findings:
        print(f"privacy-guard: {f}", file=sys.stderr)
    if findings:
        print(
            f"privacy-guard: refused, {len(findings)} finding(s). Use made-up data; mark synthetic "
            f"test lines with '{ALLOW_MARKER}'. See tools/privacy_guard.py.",
            file=sys.stderr,
        )
        return 1
    if not terms and not guard.hashes and not os.environ.get("CI"):
        print(
            "privacy-guard: note: no private term or fact-hash list found; only generic checks ran",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
