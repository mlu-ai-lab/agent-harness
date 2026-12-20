#!/usr/bin/env bash
set -euo pipefail

platform=$1
shift
case "$platform" in
    macOS)
        destination=platform=macOS
        command=(.venv/bin/python -m scripts.web_dev)
        # The UI runner uses ad-hoc signing without an APNs provisioning profile.
        set -- CODE_SIGN_ENTITLEMENTS= "$@"
        ;;
    iOS)
        device=$(xcrun simctl list devices available -j | jq -er '
          .devices["com.apple.CoreSimulator.SimRuntime.iOS-18-6"]
          | map(select(.name == "iPhone 16")) | first | .udid // empty')
        destination="platform=iOS Simulator,id=$device"
        command=(.venv/bin/python -m tests.f2_ios_launcher)
        ;;
esac

scratch=$(mktemp -d "${TMPDIR:-/tmp}/harness-apple-ui.XXXXXX")
log="$scratch/launcher.log"
if [[ "$platform" == iOS ]]; then
    command+=("$scratch/control-port" "$device")
fi
# The dev Turbopack server can stall in prepare() on the Apple runners.
WEB_DEV_BUNDLER=webpack "${command[@]}" >"$log" 2>&1 &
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
    rm -rf "$scratch"
}
trap cleanup EXIT

# Wait for both listeners before asking the dev server to compile the chat page.
# Repeated short requests for the page can disconnect while it is compiling.
ready=false
for (( attempt = 0; attempt < 60; attempt++ )); do
    kill -0 "$launcher"
    if curl -fsS --max-time 2 http://127.0.0.1:8123/openapi.json >/dev/null 2>&1 &&
       curl -fsS --max-time 2 http://127.0.0.1:3000/healthz >/dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 1
done
if [[ $ready != true ]]; then
    echo "F1 local launcher did not become ready" >&2
    exit 1
fi

# Both WebKit hosts need the chat bundles ready before the UI test types.
curl -fsS --max-time 120 http://127.0.0.1:3000/ -o "$scratch/page.html"
.venv/bin/python -m tests.f2_ios_launcher warm "$scratch/page.html"

if [[ "$platform" == iOS ]]; then
    # Compile the notification destination and its assets before WebKit opens it.
    TEST_RUNNER_F1_NOTIFICATION_RUN=$(.venv/bin/python -m tests.f2_ios_launcher prepare-notification)
    export TEST_RUNNER_F1_NOTIFICATION_RUN
    # Keep the cold web build and simulator startup from competing for resources.
    xcrun simctl bootstatus "$device" -b
    set -- ONLY_ACTIVE_ARCH=YES "$@"
    export TEST_RUNNER_F1_LAUNCHER_CONTROL_PORT
    TEST_RUNNER_F1_LAUNCHER_CONTROL_PORT=$(cat "$scratch/control-port")
else
    export TEST_RUNNER_F1_LAUNCHER_PID="$launcher"
fi

xcodebuild test -project clients/apple/HarnessShell.xcodeproj \
    -scheme "HarnessShell-$platform" -destination "$destination" \
    -parallel-testing-enabled NO CODE_SIGN_IDENTITY=- CODE_SIGNING_REQUIRED=NO "$@"
