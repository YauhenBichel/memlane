# memlane demo: init -> brief -> a fact held back by the secret scanner -> doctor -> stats.
#
# Render from the repository root (needs vhs: https://github.com/charmbracelet/vhs, and memlane on PATH):
#
#     vhs docs/demo/demo.tape
#
# Everything runs in a throwaway home made by `mktemp -d`: HOME, the XDG folders and MEMLANE_HOME point
# into it, so your own store, config and state are never read. The facts are made up
# (docs/demo/demo_facts.py), and the "leaked" key is an obviously fake AWS-style one, assembled at run
# time. The folder is removed at the end.

Output docs/demo/demo.gif

Require memlane
Require python3

Set Shell "bash"
Set FontSize 15
Set Width 1280
Set Height 820
Set Padding 18
Set TypingSpeed 35ms
Set Theme "Catppuccin Mocha"
Set Framerate 12
Set PlaybackSpeed 1.0

# --- a throwaway home (not shown) -------------------------------------------------------------
Hide
Type "export DEMO_TOOLS=$PWD/docs/demo"
Enter
Type "export DEMO=$(mktemp -d)"
Enter
Type "unset MEMLANE_LLM_HARNESS_RULES CLAUDE_CONFIG_DIR HARNESS_MEMORY_TIER_CHARS LLM_HOPS_TOKEN"
Enter
Type "export HOME=$DEMO/fake-home XDG_CONFIG_HOME=$DEMO/fake-home/.config XDG_STATE_HOME=$DEMO/fake-home/.local/state"
Enter
Type "export XDG_CACHE_HOME=$DEMO/fake-home/.cache MEMLANE_HOME=$DEMO/memlane"
Enter
Type "mkdir -p $HOME $DEMO/acme-api/.git && cd $DEMO/acme-api && export PS1='acme-api $ ' && clear"
Enter
Show

# --- 1. a store ------------------------------------------------------------------------------
Type "memlane init --yes | head -3"
Sleep 300ms
Enter
Sleep 2s

Hide
Type "python3 $DEMO_TOOLS/demo_facts.py seed >/dev/null && clear"
Enter
Show

# --- 2. the briefing a new session gets in this project ---------------------------------------
Type "memlane brief"
Sleep 300ms
Enter
Sleep 5s

# --- 3. a fact with a (fake) key is held back ---------------------------------------------------
Type "python3 $DEMO_TOOLS/demo_facts.py leak"
Sleep 300ms
Enter
Sleep 1500ms
Type "(cd $MEMLANE_HOME && memlane scan memory/projects/acme-api/staging-key.md)"
Sleep 300ms
Enter
Sleep 2500ms
Type "memlane brief >/dev/null"
Sleep 300ms
Enter
Sleep 4s

# --- 4. doctor ----------------------------------------------------------------------------------
Type "clear && memlane doctor"
Sleep 300ms
Enter
Sleep 6s

# --- 5. stats (counts only, from the metrics log) ---------------------------------------------
Type "clear && memlane stats --no-hops"
Sleep 300ms
Enter
Sleep 7s

Hide
Type 'cd / && rm -rf "${DEMO:?}"'
Enter
