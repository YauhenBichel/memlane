"""Find secrets and private data in notes: the vendored privacy rules, detect-secrets, and your own rules.

Reports name the file, the line and the rule id, never the matched text. Hits found while
briefing or by `scan --all` are moved to the quarantine folder in the state directory (never
deleted, never recalled); the owner looks at them and moves them back or removes them.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import paths, privacy

# The entropy plugins flag git SHAs and content hashes, which notes quote all the time.
_DS_SKIP = {"Base64 High Entropy String", "Hex High Entropy String"}


@dataclass(frozen=True)
class Finding:
    path: Path
    rule_id: str
    line: int

    def render(self, base: Path | None = None) -> str:
        shown = self.path
        if base is not None:
            try:
                shown = self.path.relative_to(base)
            except ValueError:
                pass
        where = f"{shown}:{self.line}" if self.line else str(shown)
        return f"{where}  {self.rule_id}"


def detect_secrets_available() -> bool:
    try:
        import detect_secrets  # noqa: F401
    except ImportError:
        return False
    return True


class Scanner:
    def __init__(self, extra_rules: Iterable[dict[str, Any]] = (), use_detect_secrets: bool = True) -> None:
        self.rules = privacy.load_rules(extra_rules)
        wanted = use_detect_secrets
        self.with_ds = wanted and detect_secrets_available()

    def _detect_secrets(self, text: str) -> list[privacy.Hit]:
        from detect_secrets.core.scan import scan_line
        from detect_secrets.settings import default_settings

        hits: list[privacy.Hit] = []
        with default_settings():
            for number, line in enumerate(text.splitlines(), start=1):
                for secret in scan_line(line):
                    if secret.type not in _DS_SKIP:
                        hits.append(privacy.Hit("DS:" + secret.type.replace(" ", "-"), "secret", number))
        return hits

    def scan_text(self, text: str) -> list[privacy.Hit]:
        hits = privacy.scan_text(text, self.rules)
        if self.with_ds:
            hits.extend(self._detect_secrets(text))
        return hits

    def scan_file(self, path: Path) -> list[Finding]:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return [Finding(path, "MEM001-not-utf8", 0)]
        except OSError:
            return [Finding(path, "MEM002-unreadable", 0)]
        return [Finding(path, h.rule_id, h.line) for h in self.scan_text(text)]

    def scan_files(self, files: Iterable[Path]) -> list[Finding]:
        out: list[Finding] = []
        for path in files:
            out.extend(self.scan_file(path))
        return out


def quarantine(path: Path, store: Path, state_dir: Path) -> Path:
    """Move a note out of the store into state/quarantine/<time>/<path in store>. Returns the new path."""
    try:
        rel = path.resolve().relative_to(store.resolve())
    except ValueError:
        rel = Path(path.name)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    target = state_dir / "quarantine" / stamp / rel
    paths.make_private_dir(target.parent)
    os.replace(path, target)
    _log(state_dir, {"at": stamp, "from": str(rel), "to": str(target.relative_to(state_dir))})
    return target


def _log(state_dir: Path, entry: dict[str, str]) -> None:
    log = state_dir / "quarantine" / "log.jsonl"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
