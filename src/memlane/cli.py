"""The `memlane` command."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import (
    __version__,
    brief,
    clients,
    config,
    doctor,
    init,
    metrics,
    migrate,
    migrate_apply,
    observe,
    paths,
    recall,
    review,
    scopes,
    stats,
)
from .scan import Finding, Scanner, quarantine
from .store import iter_md

MAX_HOOK_INPUT = 1_000_000


def _scanner(cfg: config.Config) -> Scanner:
    return Scanner(cfg.extra_rules, cfg.detect_secrets)


def _load() -> config.Config:
    """config.load(), and the config the metrics line of this command is written with."""
    cfg = config.load()
    run = metrics.current()
    if run is not None:
        run.cfg = cfg
    return cfg


# --- recall snapshots ------------------------------------------------------------------------


def _refresh_after_brief(cfg: config.Config, cwd: Path, scanner: Scanner) -> None:
    """Refresh `global` and this folder's project, with the briefing's scanner: the briefing only
    scans notes changed since its last run, and a fact it did not quarantine may still have a hit.
    The scan cache keeps this fast: only fact texts not yet seen clean are scanned."""
    if not cfg.recall.snapshots:
        return
    slug = (scopes.scope_of(cwd, cfg.scopes) or "").partition(":")[2]
    names = [recall.GLOBAL] + ([slug] if slug and slug in recall.store_names(cfg) else [])
    metrics.note_refresh(recall.refresh(cfg, scanner, names))


def _refresh_after_write(cfg: config.Config, scanner: Scanner) -> None:
    """After migrate --apply or review apply: refresh every snapshot; a failure only warns."""
    try:
        result = recall.refresh(cfg, scanner)
    except Exception as exc:  # noqa: BLE001 - the store change itself has succeeded
        metrics.set_status("refresh-failed")
        print(
            f"warning: recall snapshots not refreshed ({type(exc).__name__}); run `memlane recall --refresh`",
            file=sys.stderr,
        )
        return
    metrics.note_refresh(result)
    if result.status == "ok":
        print(
            f"recall snapshots: {result.written} written, {result.unchanged} unchanged, "
            f"{result.removed} removed, {result.errors} error(s)",
            file=sys.stderr,
        )
        if result.errors:
            print("warning: run `memlane recall --refresh` for details", file=sys.stderr)


def _recall_status(cfg: config.Config) -> int:
    folder = cfg.recall_dir
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    print(f"recall snapshots: {folder} ({'on' if cfg.recall.snapshots else 'off'})")
    if not files:
        print("no snapshots; run `memlane recall --refresh`")
    worst = 0
    for path in files:
        check = recall.check_file(path)
        state = "FAIL" if check.problems else ("warn" if check.warnings else "ok")
        worst = max(worst, 1 if check.problems else 0)
        print(f"{path.name}: {state}; " + "; ".join(check.problems + check.warnings + check.info))
    return worst


def cmd_recall(args: argparse.Namespace) -> int:
    cfg = _load()
    if not args.refresh:
        if args.scope:
            print("memlane recall: --scope goes with --refresh", file=sys.stderr)
            return 2
        return _recall_status(cfg)
    if args.scope and not recall.valid_name(args.scope):
        print(f"memlane recall: not a scope name: {args.scope!r}", file=sys.stderr)
        return 2
    result = recall.refresh(cfg, _scanner(cfg), [args.scope] if args.scope else None)
    metrics.note_refresh(result)
    metrics.set_status(result.status)
    metrics.note_gauges(cfg)
    for line in result.lines:
        print(line)
    if result.status == "no-store":
        return 1
    return 1 if result.errors else 0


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


def _note_brief(result: brief.Briefing) -> None:
    metrics.count(facts=len(result.shown), chars=result.chars, quarantined_now=result.quarantined)
    if result.scope:
        metrics.scope_counts(recall.file_scope(result.scope), {"brief_facts": len(result.shown)})
    else:
        metrics.set_status("no-store")


def cmd_brief(args: argparse.Namespace) -> int:
    if not args.hook:
        cfg = _load()
        cwd = Path(args.cwd or os.getcwd())
        scanner = _scanner(cfg)
        result = brief.build(cfg, cwd, scanner)
        _note_brief(result)
        if args.format == "json":
            print(json.dumps(brief.as_json(result, __version__), ensure_ascii=False))
        elif result.context:
            print(result.context)
        print(result.status, file=sys.stderr)
        try:
            _refresh_after_brief(cfg, cwd, scanner)
        except Exception as exc:  # noqa: BLE001 - the briefing is what this command is for
            metrics.set_status("refresh-failed")
            print(f"[memlane] recall snapshots not refreshed: {type(exc).__name__}", file=sys.stderr)
        return 0
    # Hook mode: whatever happens, print one JSON object and exit 0, so a session always starts.
    try:
        data = _hook_input()
        cfg = _load()
        cwd = Path(args.cwd or data.get("cwd") or os.getcwd())
        scanner = _scanner(cfg)
        result = brief.build(cfg, cwd, scanner)
    except Exception as exc:  # noqa: BLE001 - a hook must never fail the session
        metrics.set_status("skipped")
        print(_hook_json(f"[memlane] briefing skipped: {type(exc).__name__}", ""))
        return 0
    _note_brief(result)
    status = result.status
    try:
        _refresh_after_brief(cfg, cwd, scanner)
    except Exception as exc:  # noqa: BLE001 - nor may the snapshots
        metrics.set_status("refresh-failed")
        status += f"; recall snapshots not refreshed ({type(exc).__name__})"
    print(_hook_json(status, result.context))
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


# --- observe ---------------------------------------------------------------------------------


def _observe_mark(args: argparse.Namespace, data: dict[str, Any]) -> str:
    cfg = _load()
    session = args.session or str(data.get("session_id") or "")
    cwd = args.cwd or str(data.get("cwd") or os.getcwd())
    marked = observe.mark(cfg, session, cwd, args.agent)
    metrics.count(marked=1 if marked else 0)
    metrics.set_status("ok" if marked else "nothing")
    metrics.note_gauges(cfg)
    return (
        f"marked {marked.name}" if marked else "nothing to mark (no session id, or context-handoff missing)"
    )


def _detach(cfg: config.Config) -> str:
    """Start `memlane observe --pending` in its own session and return at once (no daemon: it ends)."""
    log = observe.observe_dir(cfg) / "last-run.log"
    paths.make_private_dir(log.parent)
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        subprocess.Popen(  # noqa: S603 - our own interpreter and module
            [sys.executable, "-m", "memlane", "observe", "--pending"],
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(fd)
    return f"observer started; log {log}"


def _observe_pending(args: argparse.Namespace) -> tuple[int, str]:
    cfg = _load()
    if args.detach:
        if not observe.markers(cfg):
            metrics.set_status("idle")
            return 0, "nothing pending"
        metrics.set_status("detached")
        return 0, _detach(cfg)
    result = observe.run_pending(cfg, _scanner(cfg), max_n=args.max)
    failed = result.status not in OBSERVE_OK
    metrics.count(
        ok=len(result.written),
        skipped=result.skipped,
        failed=1 if failed else 0,
        proposed=result.proposed,
        pending=result.pending,
    )
    metrics.set_status(result.status)
    metrics.note_gauges(cfg)
    lines = [f"observe: {result.status}" + (f" ({result.message})" if result.message else "")]
    lines += [f"wrote {path}" for path in result.written]
    lines.append(f"skipped {result.skipped}, proposed {result.proposed}, pending {result.pending}")
    return (1 if failed else 0), "\n".join(lines)


OBSERVE_OK = ("ok", "idle", "off", "busy", "offline")


def cmd_observe(args: argparse.Namespace) -> int:
    if not args.hook:
        if args.mark:
            print(_observe_mark(args, {}))
            return 0
        code, text = _observe_pending(args)
        print(text)
        return code
    # Hook mode: one JSON object, exit 0, never a failed session start or end.
    try:
        data = _hook_input()
        if args.mark:
            _observe_mark(args, data)
        else:
            _observe_pending(args)
    except Exception:  # noqa: BLE001 - a hook must never fail the session; doctor shows the state
        metrics.set_status("exception")
    print(json.dumps({"suppressOutput": True}))
    return 0


# --- review --------------------------------------------------------------------------------


def _review_propose(args: argparse.Namespace, cfg: config.Config) -> int:
    if args.no_model:
        found = review.find_candidates(review.load_facts(cfg), time.time())
        for line in review.candidate_lines(found):
            print(line)
        queued = len(observe.read_jsonl(observe.queue_file(cfg)))
        metrics.count(candidates=len(found))
        metrics.set_status("no-model")
        print(f"{len(found)} candidate(s); {queued} queued proposal(s) from the observer", file=sys.stderr)
        return 0
    result = review.propose(cfg, _scanner(cfg))
    metrics.count(
        candidates=len(result.candidates),
        proposals=result.proposals,
        dropped=sum(result.dropped.values()),
    )
    metrics.set_status(result.status)
    for reason, count in sorted(result.dropped.items()):
        print(f"not proposed: {count} x {reason}", file=sys.stderr)
    if result.status == "ok":
        print(f"{result.proposals} proposal(s) from {len(result.candidates)} candidate(s)")
        print(f"wrote {result.path} and {result.path.with_suffix('.md') if result.path else ''}")
        print("next: `memlane review show`, then `memlane review apply --accept N,... --reject N,...`")
        return 0
    print(f"memlane review: {result.status}: {result.message}", file=sys.stderr)
    return 0 if result.status == "idle" else 1


def _review_show(args: argparse.Namespace, cfg: config.Config) -> int:
    path = review.find_review(cfg, args.review)
    if path is None:
        print("memlane review: no such review; run `memlane review propose`", file=sys.stderr)
        return 1
    print(review.render_md(review.load(path), include_local=args.include_local), end="")
    return 0


def _review_apply(args: argparse.Namespace, cfg: config.Config) -> int:
    try:
        accept = review.parse_numbers(args.accept)
        reject = review.parse_numbers(args.reject)
    except ValueError as exc:
        print(f"memlane review: {exc}", file=sys.stderr)
        return 2
    scanner = _scanner(cfg)
    result = review.apply(cfg, scanner, accept, reject, name=args.review, dry_run=args.dry_run)
    metrics.count(
        accepted=len(accept), rejected=len(reject), commits=len(result.commits), dry_run=args.dry_run
    )
    metrics.set_status(result.status)
    for line in result.lines + result.commits:
        print(line)
    if result.status != "ok":
        print(f"memlane review: {result.status}: {result.message}", file=sys.stderr)
        return 2 if result.status == "error" else 1
    if not args.dry_run:
        _refresh_after_write(cfg, scanner)
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    cfg = _load()
    action = {"propose": _review_propose, "show": _review_show, "apply": _review_apply}[args.review_command]
    code = action(args, cfg)
    metrics.note_gauges(cfg)
    return code


# --- the rest --------------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    env = dict(os.environ)
    if args.root:
        env["MEMLANE_HOME"] = str(Path(args.root).expanduser().resolve())
    cfg = config.load(env)
    return init.run(
        cfg,
        yes=args.yes,
        with_bm="basic-memory" in (args.with_ or []),
        hybrid_search=args.hybrid_search,
        with_model=args.model,
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load()
    code = doctor.run(cfg, call_bm=args.bm)
    metrics.note_gauges(cfg)
    return code


def _migrate_apply(args: argparse.Namespace, cfg: config.Config) -> int:
    scanner = _scanner(cfg)
    result = migrate_apply.apply(cfg, Path(args.apply).expanduser(), scanner, dry_run=args.dry_run)
    metrics.count(**result.counts, commits=len(result.commits), dry_run=args.dry_run)
    metrics.set_status(result.status)
    for line in result.lines + result.commits:
        print(line)
    for key, value in sorted(result.counts.items()):
        print(f"{key}: {value}", file=sys.stderr)
    if result.status != "ok":
        print(f"memlane migrate: {result.status}: {result.message}", file=sys.stderr)
        return 2 if result.status == "error" else 1
    if not args.dry_run:
        _refresh_after_write(cfg, scanner)
        metrics.note_gauges(cfg)
        print(f"next: memlane migrate --verify {args.apply}", file=sys.stderr)
    return 0


def _migrate_verify(args: argparse.Namespace, cfg: config.Config) -> int:
    result = migrate_apply.verify(cfg, Path(args.verify).expanduser())
    metrics.count(**result.counts)
    metrics.set_status("ok" if result.ok else "failed")
    for line in result.lines:
        print(line)
    for key, value in sorted(result.counts.items()):
        print(f"{key}: {value}")
    print("verify: ok" if result.ok else "verify: FAILED", file=sys.stderr)
    return 0 if result.ok else 1


def _migrate_plan(args: argparse.Namespace, cfg: config.Config) -> int:
    source = Path(args.source).expanduser() if args.source else cfg.claude_projects
    if source is None or not source.is_dir():
        print(f"memlane migrate: no Claude Code projects folder at {source}", file=sys.stderr)
        return 1
    out = Path(args.out).expanduser() if args.out else cfg.state_dir / "migrate"
    plan = migrate.make_plan(source, _scanner(cfg), cfg.scopes)
    written = migrate.write_plan(plan, out)
    metrics.count(**plan.counts())  # only the top-level numbers survive: no names, no paths
    for key, value in plan.counts().items():
        print(f"{key}: {value}")
    for path in written:
        print(f"wrote {path}")
    print("The plan quotes your facts: keep it out of any repository.", file=sys.stderr)
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    if not (args.plan or args.apply or args.verify):
        print("memlane migrate: give --plan, --apply PLAN.json or --verify PLAN.json", file=sys.stderr)
        return 2
    if args.dry_run and not args.apply:
        print("memlane migrate: --dry-run goes with --apply", file=sys.stderr)
        return 2
    cfg = _load()
    if args.apply:
        return _migrate_apply(args, cfg)
    if args.verify:
        return _migrate_verify(args, cfg)
    return _migrate_plan(args, cfg)


def cmd_mcp(args: argparse.Namespace) -> int:
    from . import bm

    cfg = config.load()
    if args.print_cmd:
        spec = bm.mcp_spec(cfg, args.project)
        print(json.dumps(spec))
        return 1 if spec.get("fatal") else 0
    return bm.exec_mcp(cfg, args.project)


def cmd_mcp_config(args: argparse.Namespace) -> int:
    from . import bm

    client = clients.CLIENTS[args.client]
    command = args.command_path or clients.memlane_command()
    print(clients.render(client, clients.entry(command)), end="")
    problem = None
    try:
        spec = bm.mcp_spec(config.load(), paths.PROJECT_CLOUD)
        problem = spec.get("reason") if spec.get("argv") is None else None
    except config.ConfigError as exc:
        problem = f"memlane's config does not load ({exc}); run `memlane doctor`"
    print(clients.help_text(client, command, problem), file=sys.stderr)
    return 0


def cmd_reindex(args: argparse.Namespace) -> int:
    from . import bm

    cfg = config.load()
    projects = list(paths.PROJECTS) if args.project == "all" else [args.project]
    return bm.reindex(cfg, projects, rebuild=args.rebuild)


def cmd_stats(args: argparse.Namespace) -> int:
    cfg = config.load()
    try:
        window = stats.parse_since(args.since)
    except ValueError as exc:
        print(f"memlane stats: {exc}", file=sys.stderr)
        return 2
    report = stats.compute(cfg, window, hops=None if args.no_hops else stats.fetch_hops)
    if args.format == "json":
        print(json.dumps(report, sort_keys=True))
    else:
        print(stats.render(report), end="")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    from . import bench

    return bench.main(args.facts, args.repeat, args.format)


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
    p.add_argument(
        "--model", action="store_true", help="find a model server on this machine for the observer"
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
    p.add_argument(
        "--format",
        choices=["text", "json"],
        default=None,
        help="text (default: the fenced briefing) or json (for another tool's hook); not with --hook",
    )
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("recall", help="the recall snapshots llm-harness reads: status, or --refresh")
    p.add_argument(
        "--refresh", action="store_true", help="rewrite the snapshots from the store (scans first)"
    )
    p.add_argument("--scope", help="with --refresh: only this scope (`global` or a project slug)")
    p.set_defaults(func=cmd_recall)

    p = sub.add_parser("scan", help="look for secrets and private data; prints path, line and rule id only")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="the files staged in this git repository")
    group.add_argument("--all", action="store_true", help="the whole store; hits are quarantined")
    p.add_argument("--dry-run", action="store_true", help="with --all: report, do not quarantine")
    p.add_argument("paths", nargs="*", help="files or folders to scan (report only)")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("migrate", help="move Claude Code's auto-memory into the store: plan, apply, verify")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--plan", action="store_true", help="write a plan; read-only")
    group.add_argument(
        "--apply", metavar="PLAN.json", help="write the plan's notes into the store; the source is only read"
    )
    group.add_argument(
        "--verify", metavar="PLAN.json", help="check the store and the originals against the plan"
    )
    p.add_argument("--dry-run", action="store_true", help="with --apply: say what would be written")
    p.add_argument("--source", help="Claude Code's projects folder (default ~/.claude/projects)")
    p.add_argument("--out", help="where the plan goes (default: <state>/migrate)")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("observe", help="summarise finished sessions into history/ with a local model")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--mark", action="store_true", help="mark a finished session as pending (SessionEnd)")
    group.add_argument(
        "--pending", action="store_true", help="summarise up to 3 pending sessions, oldest first"
    )
    p.add_argument("--detach", action="store_true", help="with --pending: run in the background and return")
    p.add_argument("--hook", action="store_true", help="Claude Code hook mode (reads stdin, always exit 0)")
    p.add_argument("--session", help="with --mark: the session id (default: from the hook input)")
    p.add_argument("--cwd", help="with --mark: the session's folder (default: from the hook input)")
    p.add_argument(
        "--agent",
        choices=list(observe.AGENTS),
        default="claude-code",
        help="claude-code (history in memory/) or local (a local-model session: history in memory-local/)",
    )
    p.add_argument("--max", type=int, default=None, help="with --pending: at most this many sessions")
    p.set_defaults(func=cmd_observe)

    p = sub.add_parser(
        "review", help="find stale facts, let a local model propose fixes, apply what you accept"
    )
    review_sub = p.add_subparsers(dest="review_command", metavar="ACTION", required=True)
    q = review_sub.add_parser(
        "propose", help="find candidates and ask the model; writes <state>/review/<date>.md"
    )
    q.add_argument(
        "--no-model",
        action="store_true",
        help="only list the candidates found without a model (paths, reasons)",
    )
    q.set_defaults(func=cmd_review)
    q = review_sub.add_parser("show", help="print a review (default: the newest)")
    q.add_argument("--review", help="the review's name, like 2026-12-10 or 2026-12-10-2")
    q.add_argument(
        "--include-local",
        action="store_true",
        help="also print the text of local facts (keep it off in cloud sessions)",
    )
    q.set_defaults(func=cmd_review)
    q = review_sub.add_parser(
        "apply", help="apply accepted proposals, remember rejected ones; one git commit"
    )
    q.add_argument("--accept", help="proposal numbers to apply, like 1,4")
    q.add_argument("--reject", help="proposal numbers not to propose again for 90 days, like 2")
    q.add_argument("--review", help="the review's name (default: the newest)")
    q.add_argument("--dry-run", action="store_true", help="say what would change; change nothing")
    q.set_defaults(func=cmd_review)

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

    p = sub.add_parser(
        "mcp-config", help="print the MCP entry for Cursor, Codex or Claude Desktop (edits no file)"
    )
    p.add_argument("client", choices=list(clients.CLIENTS), help="the client to print the entry for")
    p.add_argument(
        "--command",
        dest="command_path",
        metavar="PATH",
        help="the memlane command to put in the entry (default: its full path on PATH)",
    )
    p.set_defaults(func=cmd_mcp_config)

    p = sub.add_parser("reindex", help="re-index Basic Memory after files changed outside it (slow)")
    p.add_argument("--project", choices=[*paths.PROJECTS, "all"], default="all")
    p.add_argument(
        "--rebuild", action="store_true", help="rebuild the database from the files (`bm reindex`)"
    )
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("stats", help="latencies, counts and what to fix, from <state>/metrics.jsonl")
    p.add_argument("--since", default="7d", help="the window: like 30m, 12h, 7d or 2w (default 7d)")
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.add_argument("--no-hops", action="store_true", help="do not ask llm-hops on this machine")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser(
        "bench", help="time refresh and brief on a throwaway synthetic store (never reads yours)"
    )
    p.add_argument("--facts", type=int, default=167, help="how many made-up facts (default 167)")
    p.add_argument("--repeat", type=int, default=3, help="runs per step, each on a fresh store (default 3)")
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.set_defaults(func=cmd_bench)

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
    if args.command == "brief" and args.hook and args.format:
        parser.error("brief: --format is for scripts; --hook always prints Claude Code's hook JSON")
    name = metric_name(args)
    if name:
        metrics.start(name, hook=bool(getattr(args, "hook", False)))
    code = 1
    try:
        code = int(args.func(args))
    except config.ConfigError as exc:
        metrics.discard()  # the config, and so its [metrics] switch, cannot be read: write nothing
        print(f"memlane: {exc}", file=sys.stderr)
        return 2
    except BaseException:
        metrics.set_status("exception")
        raise
    finally:
        if name:
            run = metrics.current()
            metrics.finish(code, run.cfg if run is not None else None)
    return code


def metric_name(args: argparse.Namespace) -> str | None:
    """The command's name in metrics.jsonl, or None for a command that records nothing."""
    command = args.command
    if command in ("brief", "doctor"):
        return str(command)
    if command == "recall":
        return "recall.refresh" if args.refresh else None
    if command == "observe":
        return "observe.mark" if args.mark else "observe.pending"
    if command == "review":
        return f"review.{args.review_command}"
    if command == "migrate":
        for flag in ("plan", "apply", "verify"):
            if getattr(args, flag):
                return f"migrate.{flag}"
    return None


if __name__ == "__main__":
    sys.exit(main())
