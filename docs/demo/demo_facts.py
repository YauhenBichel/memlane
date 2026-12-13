#!/usr/bin/env python3
"""Made-up facts for the demo (docs/demo/demo.tape). Never real notes.

    python3 docs/demo/demo_facts.py seed    # a few made-up facts: global and project acme-api
    python3 docs/demo/demo_facts.py leak    # one more fact holding an obviously fake AWS-style key

It writes only into `$MEMLANE_HOME`, and refuses unless both `$MEMLANE_HOME` and `$HOME` are inside
the system's temporary folder: the demo runs with a throwaway home, never yours. The fake key is
assembled at run time, so no file in this repository holds a secret-shaped string.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = "acme-api"
FACTS = {
    "global/small-prs.md": (
        "Small pull requests",
        "rule",
        "global",
        "Prefer small pull requests with tests; run `uv run pytest -q` and `ruff check .` before pushing.",
    ),
    "global/answer-style.md": (
        "Answer style",
        "preference",
        "global",
        "Answer in short sentences and name the trade-off before showing code.",
    ),
    f"projects/{PROJECT}/service.md": (
        "acme-api service",
        "fact",
        f"project:{PROJECT}",
        "acme-api listens on 127.0.0.1:8080; the health check is GET /healthz and must answer in 200 ms.",
    ),
    f"projects/{PROJECT}/deploy.md": (
        "acme-api deploy",
        "reference",
        f"project:{PROJECT}",
        "Deploy acme-api with `make deploy STAGE=staging`; never restart the shared gateway by hand.",
    ),
}


def _fake_key() -> str:
    # The AWS documentation's shape with an obviously fake body; matches the scanner's AWS rules.
    return "AKIA" + "FAKEDEMOKEY" + "00000"


def _inside_temp(path: Path) -> bool:
    return path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())


def _root() -> Path:
    store, home = os.environ.get("MEMLANE_HOME", ""), os.environ.get("HOME", "")
    if not store or not home or not _inside_temp(Path(store)) or not _inside_temp(Path(home)):
        sys.exit("demo_facts: MEMLANE_HOME and HOME must point into a temporary folder; refusing")
    return Path(store) / "memory"


def _write(path: Path, title: str, kind: str, scope: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {title}\ntype: {kind}\nscope: {scope}\nsensitivity: cloud\n---\n{body}\n",
        encoding="utf-8",
    )


def main(argv: list[str]) -> int:
    if argv not in (["seed"], ["leak"]):
        print(__doc__, file=sys.stderr)
        return 2
    root = _root()
    if argv == ["seed"]:
        for rel, (title, kind, scope, body) in FACTS.items():
            _write(root / rel, title, kind, scope, body)
        print(f"{len(FACTS)} made-up facts written")
        return 0
    rel = f"projects/{PROJECT}/staging-key.md"
    body = f"Staging deploy key for acme-api: {_fake_key()} (rotate monthly)."
    _write(root / rel, "Staging key", "fact", f"project:{PROJECT}", body)
    print(f"wrote memory/{rel}: a fact with a (fake) AWS access key in it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
