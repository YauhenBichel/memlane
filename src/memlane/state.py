"""state.json in the state directory: when the store was last scanned and what the last briefing held."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import paths


def load(state_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(state_dir: Path, data: dict[str, Any]) -> None:
    """Write atomically, so a hook killed half-way leaves the old file."""
    paths.make_private_dir(state_dir)
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, state_dir / "state.json")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
