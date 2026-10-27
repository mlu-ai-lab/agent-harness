#!/usr/bin/env bash
# Print a ready-to-paste prompt from docs/prompts/, with placeholders filled in.
# Usage: scripts/prompt.sh <name> [block-number] [KEY=value ...]
#   scripts/prompt.sh milestone-start 1 M=M0 | pbcopy
#   scripts/prompt.sh review n=42 issue=7 | pbcopy
set -euo pipefail
name=$1; shift
block=1
if [[ "${1:-}" =~ ^[0-9]+$ ]]; then block=$1; shift; fi
text=$(awk -v want="$block" '/^```/{f=!f; if(f) n++; next} f && n==want' "docs/prompts/$name.md")
for kv in "$@"; do k=${kv%%=*}; v=${kv#*=}; text=${text//<$k>/$v}; done
printf '%s\n' "$text"
