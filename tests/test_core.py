"""frontmatter, paths, config, scopes and store. All data is made up."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from memlane import config, frontmatter, paths, scopes, store
from memlane.config import HARD_CAP, ConfigError

# --- frontmatter ---------------------------------------------------------------------------------


def test_frontmatter_scalars_lists_and_quotes() -> None:
    text = (
        "---\n"
        "title: Preferred test runner\n"
        'quoted: "a: b # not a comment"\n'
        "single: 'it''s'\n"
        "pin: true\n"
        "off: no\n"
        "empty:\n"
        "tags: [one, two]\n"
        "items:\n"
        "  - first\n"
        "  - second\n"
        "plain: value # trailing comment\n"
        "---\n"
        "Body line.\n"
    )
    meta, body = frontmatter.parse(text)
    assert meta["title"] == "Preferred test runner"
    assert meta["quoted"] == "a: b # not a comment"
    assert meta["single"] == "it's"
    assert meta["pin"] is True
    assert meta["off"] is False
    assert meta["empty"] is None
    assert meta["tags"] == ["one", "two"]
    assert meta["items"] == ["first", "second"]
    assert meta["plain"] == "value"
    assert body == "Body line.\n"


def test_frontmatter_nested_and_block() -> None:
    text = (
        "---\nmetadata:\n  type: feedback\n  name: Short answers\n"
        "description: |\n  line one\n  line two\n---\nx"
    )
    meta, _ = frontmatter.parse(text)
    assert frontmatter.get(meta, "type") == "feedback"
    assert frontmatter.get(meta, "name") == "Short answers"
    assert meta["description"] == "line one\nline two"
    assert frontmatter.get(meta, "missing") is None


@pytest.mark.parametrize(
    "text", ["no frontmatter", "---\nkey: value\nnever closed", "--- not a fence\n---\n"]
)
def test_frontmatter_absent_or_unclosed(text: str) -> None:
    meta, body = frontmatter.parse(text)
    assert meta == {}
    assert body == text


# --- paths and config ------------------------------------------------------------------------


def test_xdg_paths_follow_the_environment(env: dict[str, str]) -> None:
    assert paths.config_dir(env) == Path(env["XDG_CONFIG_HOME"]) / "memlane"
    assert paths.state_dir(env) == Path(env["XDG_STATE_HOME"]) / "memlane"
    assert paths.cache_dir(env) == Path(env["XDG_CACHE_HOME"]) / "memlane"
    assert paths.default_store(env) == Path(env["HOME"]) / "memlane"


def test_xdg_defaults_without_variables(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path)}
    assert paths.config_dir(env) == tmp_path / ".config" / "memlane"
    assert paths.state_dir(env) == tmp_path / ".local" / "state" / "memlane"
    assert paths.cache_dir(env) == tmp_path / ".cache" / "memlane"


def test_private_dir_is_0700(tmp_path: Path) -> None:
    folder = tmp_path / "a" / "b"
    paths.make_private_dir(folder)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_synced_folder_is_named(tmp_path: Path) -> None:
    assert paths.synced_folder(tmp_path / "Dropbox" / "notes") is not None
    assert paths.synced_folder(tmp_path / "plain") is None


def test_config_defaults(env: dict[str, str]) -> None:
    cfg = config.load(env)
    assert cfg.store == Path(env["HOME"]) / "memlane"
    assert cfg.budget.total <= HARD_CAP
    assert cfg.bm_search == "text"
    assert cfg.cloud_project.name == "memory"
    assert cfg.local_project.name == "memory-local"


def test_config_store_override(env: dict[str, str], tmp_path: Path) -> None:
    env = dict(env, MEMLANE_HOME=str(tmp_path / "elsewhere"))
    assert config.load(env).store == tmp_path / "elsewhere"


def _write_config(env: dict[str, str], text: str) -> None:
    folder = paths.config_dir(env)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(text, encoding="utf-8")


def test_config_budget_over_cap_is_an_error(env: dict[str, str]) -> None:
    _write_config(env, "[brief]\nglobal_chars = 5000\nproject_chars = 2500\n")
    with pytest.raises(ConfigError, match="cap"):
        config.load(env)


def test_config_negative_budget_is_an_error(env: dict[str, str]) -> None:
    _write_config(env, "[brief]\nglobal_chars = -1\n")
    with pytest.raises(ConfigError):
        config.load(env)


def test_config_search_mode(env: dict[str, str]) -> None:
    _write_config(env, '[basic_memory]\nsearch = "hybrid"\n')
    assert config.load(env).bm_search == "hybrid"
    _write_config(env, '[basic_memory]\nsearch = "vector"\n')
    with pytest.raises(ConfigError):
        config.load(env)


def test_config_broken_toml(env: dict[str, str]) -> None:
    _write_config(env, "this is = = not toml")
    with pytest.raises(ConfigError):
        config.load(env)


def test_rendered_default_config_loads(env: dict[str, str], tmp_path: Path) -> None:
    _write_config(env, config.render_default(tmp_path / "store", "hybrid"))
    cfg = config.load(env)
    assert cfg.store == tmp_path / "store"
    assert cfg.bm_search == "hybrid"


# --- scopes ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "slug"),
    [
        ("My Project", "my-project"),
        ("Cafe\u0301 App", "cafe-app"),
        ("a..b", "a.b"),
        ("...hidden", "hidden"),
        ("global", "global-repo"),
        ("GLOBAL", "global-repo"),
        ("", "root"),
        ("x" * 80, "x" * 64),
    ],
)
def test_clean_slug(raw: str, slug: str) -> None:
    assert scopes.clean_slug(raw) == slug
    assert scopes.valid_slug(slug)


@pytest.mark.parametrize("slug", ["global", "", "-x", "Upper", "a..b", "x" * 65, "a/b", ".x"])
def test_invalid_slugs(slug: str) -> None:
    assert not scopes.valid_slug(slug)


def test_scope_of_git_root(tmp_path: Path) -> None:
    repo = tmp_path / "Shop Front"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "deep").mkdir(parents=True)
    assert scopes.scope_of(repo / "src" / "deep", {}) == "project:shop-front"
    assert scopes.scope_of(tmp_path, {}) is None


def test_scope_roots_override_and_clash(tmp_path: Path) -> None:
    one = tmp_path / "team" / "app"
    two = tmp_path / "other" / "app"
    for repo in (one, two):
        (repo / ".git").mkdir(parents=True)
    table = {"roots": {str(one): "app"}}
    assert scopes.slug_for(one, table) == "app"
    assert scopes.slug_for(two, table) == "other-app"


# --- store -------------------------------------------------------------------------------------


def test_note_fields(tmp_path: Path, write_note) -> None:  # type: ignore[no-untyped-def]
    path = write_note(tmp_path, "runner", "Use pytest.", title="Runner", sensitivity="cloud", pin=True)
    note = store.read_note(path)
    assert note is not None
    assert (note.title, note.sensitivity, note.pin, note.type, note.text) == (
        "Runner",
        "cloud",
        True,
        "fact",
        "Use pytest.",
    )


@pytest.mark.parametrize("value", [None, "local", "Cloud", "cloud-ish", "yes"])
def test_sensitivity_is_cloud_only_when_exact(tmp_path: Path, write_note, value: str | None) -> None:  # type: ignore[no-untyped-def]
    meta = {} if value is None else {"sensitivity": value}
    note = store.read_note(write_note(tmp_path, "n", "text", title="t", **meta))
    assert note is not None
    assert note.sensitivity == "local"


def test_big_and_binary_notes_are_skipped(tmp_path: Path) -> None:
    big = tmp_path / "big.md"
    big.write_text("x" * (store.MAX_NOTE_BYTES + 1), encoding="utf-8")
    binary = tmp_path / "bin.md"
    binary.write_bytes(b"\xff\xfe\x00")
    assert store.read_note(big) is None
    assert store.read_note(binary) is None


def test_iter_md_skips_hidden_and_symlinks(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.md").write_text("x", encoding="utf-8")
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-outside.md"
    outside.write_text("o", encoding="utf-8")
    (tmp_path / "link.md").symlink_to(outside)
    assert [p.name for p in store.iter_md(tmp_path)] == ["a.md"]


def test_scope_dir(tmp_path: Path) -> None:
    assert store.scope_dir(tmp_path, "global") == tmp_path / "global"
    assert store.scope_dir(tmp_path, "project:shop") == tmp_path / "projects" / "shop"
    assert store.scope_dir(tmp_path, "project:../up") is None
    assert store.scope_dir(tmp_path, "team:x") is None
