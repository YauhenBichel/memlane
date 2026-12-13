"""Find secrets and private data in notes: the vendored privacy rules, detect-secrets, and your own rules.

Reports name the file, the line and the rule id, never the matched text. Hits found while
briefing or by `scan --all` are moved to the quarantine folder in the state directory (never
deleted, never recalled); the owner looks at them and moves them back or removes them.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from importlib import metadata
from pathlib import Path
from typing import Any

from . import __version__, paths, privacy

# The entropy plugins flag git SHAs and content hashes, which notes quote all the time. They are
# switched off (by class name) rather than run and their findings dropped: each plugin's findings
# are judged on their own, so the other plugins find the same, and an entropy plugin on a long
# line costs most of a scan (row 160). Their findings are still dropped, should one ever run.
_DS_SKIP = {"Base64 High Entropy String", "Hex High Entropy String"}
_DS_SKIP_PLUGINS = ("Base64HighEntropyString", "HexHighEntropyString")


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


def _detect_secrets_version() -> str:
    try:
        return metadata.version("detect-secrets")
    except metadata.PackageNotFoundError:
        return ""


class Scanner:
    def __init__(self, extra_rules: Iterable[dict[str, Any]] = (), use_detect_secrets: bool = True) -> None:
        extra = list(extra_rules)
        self.rules = privacy.load_rules(extra)
        wanted = use_detect_secrets
        self.with_ds = wanted and detect_secrets_available()
        self._extra = extra

    @cached_property
    def identity(self) -> str:
        """SHA-256 of everything that decides a verdict: memlane's version, the vendored rules, your
        own rules, and detect-secrets (on or off, its version, the skipped plugins). A cached verdict
        counts only under the same identity, so new rules or a new detect-secrets mean a new scan."""
        blob = json.dumps(
            {
                "memlane": __version__,
                "rules": privacy.vendored_ruleset(),
                "extra": self._extra,
                "ds_version": _detect_secrets_version() if self.with_ds else None,
                "skip": sorted(_DS_SKIP),
                "off": sorted(_DS_SKIP_PLUGINS),
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _detect_secrets(self, text: str) -> list[privacy.Hit]:
        from detect_secrets.core.scan import scan_line
        from detect_secrets.settings import default_settings

        hits: list[privacy.Hit] = []
        with default_settings() as settings:
            settings.disable_plugins(*_DS_SKIP_PLUGINS)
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
