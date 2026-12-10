#!/usr/bin/env python3
"""Refresh the vendored privacy rules from an llm-harness checkout.

    python tools/vendor_rules.py /path/to/llm-harness

Copies the `kind: privacy` rules of `rules/ruleset.v1.json` into
`src/memlane/rules/privacy-rules.v1.json`, without their `rationale` text, and
records the source version and commit. llm-harness is Apache-2.0: keep
`src/memlane/rules/LICENSE.llm-harness` and the NOTICE line when you change this.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "src"))

from memlane.privacy import privacy_rules_of  # noqa: E402

TARGET = HERE / "src" / "memlane" / "rules" / "privacy-rules.v1.json"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    checkout = Path(argv[0]).expanduser()
    source = json.loads((checkout / "rules" / "ruleset.v1.json").read_text(encoding="utf-8"))
    commit = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    out = {
        "source": "llm-harness rules/ruleset.v1.json",
        "source_version": source.get("version", ""),
        "source_commit": commit,
        "license": "Apache-2.0, see LICENSE.llm-harness beside this file",
        "changes": "only the rules of kind 'privacy'; their 'rationale' fields removed",
        "rules": privacy_rules_of(source),
    }
    TARGET.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(out['rules'])} rules to {TARGET.relative_to(HERE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
