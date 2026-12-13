"""`memlane mcp-config`: the MCP entry to paste into another client (design 10.2, step 5).

memlane prints the entry and never edits another tool's config file. The entry always runs
`memlane mcp --project memory`: Cursor, Codex and Claude Desktop may all send what the server
returns to a cloud model, so they get the cloud-safe project only, never `memory-local`.

Clients started from a desktop launcher do not see the shell's PATH or its XDG variables, so the
entry names memlane by its absolute path when it can, and carries the variables that move
memlane's folders (only those that are set; their values are paths, never secrets).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .paths import APP, PROJECT_CLOUD

SERVER_NAME = "basic-memory"  # the same name as the plugin's .mcp.json
# Variables `memlane mcp` reads to find its config, state, store and `bm`.
PASSED_ENV = ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "MEMLANE_HOME", "MEMLANE_BM")
# Basic Memory takes about 4 s to start (P0); Codex's default start-up timeout is 10 s.
CODEX_STARTUP_TIMEOUT_S = 30


@dataclass(frozen=True)
class Client:
    name: str
    label: str
    fmt: str  # "json" (an `mcpServers` object) or "toml" (a `[mcp_servers.<name>]` table)
    where: tuple[str, ...]  # where the user pastes it, for the help text only


CLIENTS: dict[str, Client] = {
    "cursor": Client(
        "cursor",
        "Cursor",
        "json",
        (
            "~/.cursor/mcp.json (every project), or .cursor/mcp.json in one project",
            "merge the entry into an existing `mcpServers` object; do not replace the file",
        ),
    ),
    "codex": Client(
        "codex",
        "Codex",
        "toml",
        ("~/.codex/config.toml (or $CODEX_HOME/config.toml)", "append the table; do not replace the file"),
    ),
    "claude-desktop": Client(
        "claude-desktop",
        "Claude Desktop",
        "json",
        (
            "macOS: ~/Library/Application Support/Claude/claude_desktop_config.json",
            "or Settings > Developer > Edit Config; merge into `mcpServers`, then restart Claude Desktop",
        ),
    ),
}


def memlane_command(env: Mapping[str, str] | None = None, argv0: str | None = None) -> str:
    """The absolute path of the `memlane` command, or plain `memlane` when it cannot be found.

    PATH first (a `uv tool` or `pipx` shim keeps working across upgrades), then the running
    program when it is a `memlane` script. Symlinks are not resolved on purpose: the shim is
    the stable name, the tool's virtual environment behind it is not.
    """
    env = os.environ if env is None else env
    found = shutil.which(APP, path=env.get("PATH"))
    if found:
        return str(Path(found).absolute())
    argv0 = sys.argv[0] if argv0 is None else argv0
    if argv0 and Path(argv0).name == APP and Path(argv0).is_file():
        return str(Path(argv0).absolute())
    return APP


def entry(command: str, env: Mapping[str, str] | None = None) -> dict[str, object]:
    """The server entry: command, args and env. The env always pins the project lock."""
    env = os.environ if env is None else env
    passed = {key: env[key] for key in PASSED_ENV if env.get(key)}
    passed["BASIC_MEMORY_MCP_PROJECT"] = PROJECT_CLOUD
    return {"command": command, "args": ["mcp", "--project", PROJECT_CLOUD], "env": passed}


def _toml_str(value: str) -> str:
    """A TOML basic string (JSON's escaping is valid TOML for these characters)."""
    return json.dumps(value, ensure_ascii=False)


def render(client: Client, server: dict[str, object]) -> str:
    """The text to paste, for one client."""
    if client.fmt == "json":
        return json.dumps({"mcpServers": {SERVER_NAME: server}}, indent=2) + "\n"
    command = str(server["command"])
    args = server["args"]
    env = server["env"]
    assert isinstance(args, list) and isinstance(env, dict)  # noqa: S101 - built by entry()
    lines = [
        f"[mcp_servers.{SERVER_NAME}]",
        f"command = {_toml_str(command)}",
        "args = [" + ", ".join(_toml_str(str(a)) for a in args) + "]",
        f"startup_timeout_sec = {CODEX_STARTUP_TIMEOUT_S}",
        "",
        f"[mcp_servers.{SERVER_NAME}.env]",
        *(f"{key} = {_toml_str(str(value))}" for key, value in env.items()),
    ]
    return "\n".join(lines) + "\n"


def help_text(client: Client, command: str, problem: str | None) -> str:
    """Where to paste it, and what to check; printed to stderr so stdout stays pasteable."""
    lines = [f"# {client.label}: paste the entry above into " + client.where[0]]
    lines += [f"# {line}" for line in client.where[1:]]
    lines.append(
        f"# It serves your cloud-safe notes ({PROJECT_CLOUD}/) only. "
        f"memlane edits no file of {client.label}'s."
    )
    if command == APP:
        lines.append("# `memlane` is not on PATH here: put its full path (`which memlane`) in `command`.")
    if problem:
        lines.append(f"# Note: {problem}")
    return "\n".join(lines)
