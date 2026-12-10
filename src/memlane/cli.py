"""The `memlane` command."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__, brief, config, doctor, init, migrate, paths
from .scan import Finding, Scanner, quarantine
from .store import iter_md

MAX_HOOK_INPUT = 1_000_000


def _scanner(cfg: config.Config) -> Scanner:
    return Scanner(cfg.extra_rules, cfg.detect_secrets)


# --- brief -----------------------------------------------------------------------------------


def _hook_input() -> dict[str, Any]:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read(MAX_HOOK_INPUT) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _hook_json(status: str, context: str) -> str:
    out: dict[str, Any] = {"systemMessage": status}
    if context:
        out["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": context}
    return json.dumps(out)


def cmd_brief(args: argparse.Namespace) -> int:
    if not args.hook:
        cfg = config.load()
        result = brief.build(cfg, Path(args.cwd or os.getcwd()), _scanner(cfg))
        if result.context:
            print(result.context)
        print(result.status, file=sys.stderr)
        return 0
    # Hook mode: whatever happens, print one JSON object and exit 0, so a session always starts.
    try:
        data = _hook_input()
        cfg = config.load()
        result = brief.build(cfg, Path(args.cwd or data.get("cwd") or os.getcwd()), _scanner(cfg))
        print(_hook_json(result.status, result.context))
    except Exception as exc:  # noqa: BLE001 - a hook must never fail the session
        print(_hook_json(f"[memlane] briefing skipped: {type(exc).__name__}", ""))
    return 0


# --- scan ------------------------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> bytes:
    return subprocess.run(  # noqa: S603, S607 - fixed git argv
        ["git", *args], cwd=cwd, capture_output=True, check=True, timeout=60
    ).stdout


def _staged(scanner: Scanner, cwd: Path) -> list[Finding]:
    names = [
        n
        for n in _git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], cwd).split(b"\0")
        if n
    ]
    findings: list[Finding] = []
    for raw in names:
        name = raw.decode("utf-8", "surrogateescape")
        blob = _git(["show", f":{name}"], cwd)
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(Finding(Path(name), "MEM001-not-utf8", 0))
            continue
        findings += [Finding(Path(name), h.rule_id, h.line) for h in scanner.scan_text(text)]
    return findings


def _paths_of(args: list[str]) -> list[Path]:
    out: list[Path] = []
    for arg in map(Path, args):
        out.extend(iter_md(arg) if arg.is_dir() else [arg])
    return out


def _collect(
    args: argparse.Namespace, cfg: config.Config, scanner: Scanner
) -> tuple[list[Finding], Path | None]:
    if args.staged:
        return _staged(scanner, Path.cwd()), None
    if args.all:
        files = [*iter_md(cfg.cloud_project), *iter_md(cfg.local_project)]
        return scanner.scan_files(files), cfg.store
    return scanner.scan_files(_paths_of(args.paths)), None


def cmd_scan(args: argparse.Namespace) -> int:
    cfg = config.load()
    findings, base = _collect(args, cfg, _scanner(cfg))
    for f in findings:
        print(f.render(base))
    if args.all and not args.dry_run:
        for path in sorted({f.path for f in findings}):
            print(
                f"quarantined: {path.relative_to(cfg.store)} -> {quarantine(path, cfg.store, cfg.state_dir)}"
            )
    if not findings:
        print("memlane scan: nothing found", file=sys.stderr)
    return 1 if findings else 0


# --- the rest --------------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    env = dict(os.environ)
    if args.root:
        env["MEMLANE_HOME"] = str(Path(args.root).expanduser().resolve())
    cfg = config.load(env)
    return init.run(
        cfg, yes=args.yes, with_bm="basic-memory" in (args.with_ or []), hybrid_search=args.hybrid_search
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    return doctor.run(config.load(), call_bm=args.bm)


def cmd_migrate(args: argparse.Namespace) -> int:
    if not args.plan:
        print("memlane migrate: only --plan exists in 0.1.0 (--apply comes in 0.2.0)", file=sys.stderr)
        return 2
    cfg = config.load()
    source = Path(args.source).expanduser() if args.source else cfg.claude_projects
    if source is None or not source.is_dir():
        print(f"memlane migrate: no Claude Code projects folder at {source}", file=sys.stderr)
        return 1
    out = Path(args.out).expanduser() if args.out else cfg.state_dir / "migrate"
    plan = migrate.make_plan(source, _scanner(cfg), cfg.scopes)
    written = migrate.write_plan(plan, out)
    for key, value in plan.counts().items():
        print(f"{key}: {value}")
    for path in written:
        print(f"wrote {path}")
    print("The plan quotes your facts: keep it out of any repository.", file=sys.stderr)
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from . import bm

    cfg = config.load()
    if args.print_cmd:
        spec = bm.mcp_spec(cfg, args.project)
        print(json.dumps(spec))
        return 1 if spec.get("fatal") else 0
    return bm.exec_mcp(cfg, args.project)


def cmd_reindex(args: argparse.Namespace) -> int:
    from . import bm

    cfg = config.load()
    projects = list(paths.PROJECTS) if args.project == "all" else [args.project]
    return bm.reindex(cfg, projects, rebuild=args.rebuild)


def cmd_paths(args: argparse.Namespace) -> int:
    cfg = config.load()
    print(json.dumps({"config": str(cfg.config_dir), "state": str(cfg.state_dir), "store": str(cfg.store)}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memlane", description="One local fact store for your LLM sessions."
    )
    parser.add_argument("--version", action="version", version=f"memlane {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="create the store, its git repositories and config.toml")
    p.add_argument("--root", help=f"where the store goes (default ~/{paths.APP})")
    p.add_argument("--yes", action="store_true", help="answer yes to every question")
    p.add_argument("--with", dest="with_", action="append", choices=["basic-memory"], help="optional add-ons")
    p.add_argument(
        "--hybrid-search",
        action="store_true",
        help="Basic Memory: semantic search (about 430 MB RAM per session instead of 230 MB)",
    )
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor", help="show paths, store counts and problems")
    p.add_argument("--bm", action="store_true", help="also ask Basic Memory for its version and state (slow)")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("brief", help="print the briefing for this folder")
    p.add_argument(
        "--hook", action="store_true", help="Claude Code SessionStart hook mode (JSON, always exit 0)"
    )
    p.add_argument("--cwd", help="the folder to brief for (default: the current one)")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("scan", help="look for secrets and private data; prints path, line and rule id only")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="the files staged in this git repository")
    group.add_argument("--all", action="store_true", help="the whole store; hits are quarantined")
    p.add_argument("--dry-run", action="store_true", help="with --all: report, do not quarantine")
    p.add_argument("paths", nargs="*", help="files or folders to scan (report only)")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("migrate", help="plan the move of Claude Code's auto-memory into the store")
    p.add_argument("--plan", action="store_true", help="write a plan; read-only")
    p.add_argument("--source", help="Claude Code's projects folder (default ~/.claude/projects)")
    p.add_argument("--out", help="where the plan goes (default: <state>/migrate)")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("mcp", help="run Basic Memory's MCP server, locked to one project")
    p.add_argument(
        "--project",
        choices=list(paths.PROJECTS),
        default=paths.PROJECT_CLOUD,
        help="memory (default; safe for cloud models) or memory-local (local models only)",
    )
    p.add_argument(
        "--print-cmd", action="store_true", help="print the command and env as JSON (for the plugin)"
    )
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("reindex", help="re-index Basic Memory after files changed outside it (slow)")
    p.add_argument("--project", choices=[*paths.PROJECTS, "all"], default="all")
    p.add_argument(
        "--rebuild", action="store_true", help="rebuild the database from the files (`bm reindex`)"
    )
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("paths", help="print the config, state and store paths as JSON")
    p.set_defaults(func=cmd_paths)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    if args.command == "scan" and not (args.staged or args.all or args.paths):
        parser.error("scan needs --staged, --all or paths")
    try:
        result: int = args.func(args)
    except config.ConfigError as exc:
        print(f"memlane: {exc}", file=sys.stderr)
        return 2
    return result


if __name__ == "__main__":
    sys.exit(main())
