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
         prompt="/skill:implement #$n. Follow AGENTS.md. Test first; open a PR (with \"Closes #$n\") when CI is green; don't merge. If a test owned by another ticket starts passing, remove its strict-xfail marker and say so in the PR description." ;;
  *)     echo "agent must be pi or codex"; exit 1 ;;
esac

created=$(orca worktree create --name "$name" --setup run --json)
wt=$(printf '%s' "$created" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["worktree"]["path"])')
echo "$wt" > "$state/worktree"
# Terminal surface: the agent CLI runs with its own settings (never Orca's chat default model),
# and Orca returns a terminal handle that fix-loop.sh can type into.
out=$(orca agent launch --agent "$agent" --surface terminal --worktree "path:$wt" \
        --model "$model" --effort medium --prompt "$prompt" --focus --json)
handle=$(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["outcome"].get("handle",""))')
[[ -n $handle ]] || { echo "Launch returned no terminal handle:"; echo "$out"; exit 1; }
echo "$handle" > "$state/implementer"
echo "Started $name: $agent on $model (medium), terminal $handle."
echo "When its PR is open and CI is green: scripts/fix-loop.sh $n"
