#!/usr/bin/env bash
# One test database per worktree (from M1), so parallel crash suites don't collide.
set -euo pipefail
name="harness_$(git branch --show-current | tr -c 'a-zA-Z0-9\n' '_')"
createdb "$name" 2>/dev/null || true
echo "TEST_DATABASE_URL=postgresql://localhost/$name" > .env.test
