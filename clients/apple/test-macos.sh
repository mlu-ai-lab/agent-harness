#!/usr/bin/env bash
set -euo pipefail

log=$(mktemp "${TMPDIR:-/tmp}/harness-mac-ui.XXXXXX")
.venv/bin/python -m scripts.web_dev >"$log" 2>&1 &
launcher=$!
cleanup() {
    local status=$?
    if [[ $(jobs -pr) == "$launcher" ]]; then
        kill "$launcher" 2>/dev/null || true
    fi
    wait "$launcher" 2>/dev/null || true
    if (( status != 0 )); then
        cat "$log"
    fi
    rm -f "$log"
}
trap cleanup EXIT

# Warm the chat page and require the harness itself to answer.
ready=false
for (( attempt = 0; attempt < 60; attempt++ )); do
    kill -0 "$launcher"
    if curl -fsS --max-time 2 http://127.0.0.1:8123/openapi.json >/dev/null 2>&1 &&
       curl -fsS --max-time 5 http://127.0.0.1:3000/ >/dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 1
done
if [[ $ready != true ]]; then
    echo "F1 local launcher did not become ready" >&2
    exit 1
fi

TEST_RUNNER_F1_LAUNCHER_PID="$launcher" xcodebuild test \
    -project clients/apple/HarnessShell.xcodeproj \
    -scheme HarnessShell-macOS -destination 'platform=macOS' \
    -parallel-testing-enabled NO CODE_SIGN_IDENTITY=- CODE_SIGNING_REQUIRED=NO "$@"
