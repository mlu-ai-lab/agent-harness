#!/usr/bin/env bash
# Start a ticket in its own Orca worktree: agent in a terminal, explicit model, handle saved for fix-loop.sh.
# Usage: scripts/start-ticket.sh <issue> <slug>          # Pi implements (Luna, or Sol if the ticket says so)
#        scripts/start-ticket.sh <issue> t0 codex        # Codex writes T0 (gpt-6.1-sol)
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."   # the main checkout, from anywhere
n=$1; slug=$2; agent=${3:-pi}; M=${M:-M0}
name="issue-$n-$slug"
state="$HOME/.agent-harness/loop/issue-$n"; mkdir -p "$state"
git fetch -q origin main

needs_sol=no
gh issue view "$n" --json body -q .body | grep -q "Model: gpt-6.1-sol" && needs_sol=yes

case $agent in
  codex) model=gpt-6.1-sol
         prompt=$(scripts/prompt.sh t0-codex n="$n" M="$M") ;;
  pi)    [[ $needs_sol == yes ]] && model=openai-codex/gpt-6.1-sol || model=openai-codex/gpt-6-luna
         # Pi invokes skills as /skill:<name> (a bare /name is a prompt template in Pi).
         prompt="/skill:implement #$n. Follow AGENTS.md. Test first. Do NOT run git commit, git push or gh pr: the harness commits, pushes and opens the PR for you when you stop. Finish when the issue's tests pass locally (uv run pytest -m \"not crash and not live\" and uv run pytest -m crash), then write a short summary as your last message. If a test owned by another ticket starts passing, remove its strict-xfail marker and mention it in the summary." ;;
  *)     echo "agent must be pi or codex"; exit 1 ;;
esac

created=$(orca worktree create --name "$name" --setup run --json)
wt=$(printf '%s' "$created" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["worktree"]["path"])')
echo "$wt" > "$state/worktree"
handle_of() { python3 -c '
import json,sys
def find(o):
    if isinstance(o,dict):
        if isinstance(o.get("handle"),str) and o["handle"].startswith("term_"): return o["handle"]
        for v in o.values():
            h=find(v)
            if h: return h
    if isinstance(o,list):
        for v in o:
            h=find(v)
            if h: return h
    return ""
print(find(json.load(sys.stdin)))'; }

if [[ $agent == pi ]]; then
  # Orca can't set Pi's model at launch, so run the Pi CLI directly in an Orca terminal.
  # pi-sandbox blocks the macOS Keychain, where gh keeps its token, so pass the token in GH_TOKEN.
  # It's read inside the new terminal at launch, so it never appears in this script's output.
  # The sandbox can't read ~/.gitconfig (a symlink into ~/dotfiles), so git uses a small agent-only config instead.
  cmd="GH_TOKEN=\$(gh auth token) GIT_CONFIG_GLOBAL=$HOME/.config/git/agent.gitconfig pi --model $model --thinking medium $(printf '%q' "$prompt")"
  out=$(orca terminal create --worktree "path:$wt" --title "Pi #$n" --command "$cmd" --json)
else
  # Terminal surface: the agent CLI runs with its own settings, never Orca's chat default model.
  out=$(orca agent launch --agent "$agent" --surface terminal --worktree "path:$wt" \
          --model "$model" --effort medium --prompt "$prompt" --focus --json)
fi
handle=$(printf '%s' "$out" | handle_of)
if [[ -z $handle ]]; then
  echo "Launch returned no terminal handle:"; echo "$out"
  b=$(git -C "$wt" branch --show-current 2>/dev/null || true)
  orca worktree rm --worktree "path:$wt" --force --json >/dev/null 2>&1 || true   # don't leave a half-started worktree
  [[ -n $b ]] && git branch -D "$b" >/dev/null 2>&1 || true
  rm -f "$state/worktree"; exit 1
fi
echo "$handle" > "$state/implementer"
echo "Started $name: $agent on $model (medium), terminal $handle."
echo "When its PR is open and CI is green: scripts/fix-loop.sh $n"
