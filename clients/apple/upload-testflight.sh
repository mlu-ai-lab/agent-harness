#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

archive=$1
missing=()
for credential in APPLE_TEAM_ID APP_STORE_CONNECT_KEY_ID APP_STORE_CONNECT_ISSUER_ID APP_STORE_CONNECT_API_KEY; do
    case "${!credential:-}" in
        ''|REPLACE_ME) missing+=("$credential") ;;
    esac
done
if [[ -n ${missing[*]:-} ]]; then
    echo "TestFlight upload skipped. Set these secrets in Doppler agent-harness/ci."
    printf '  %s\n' "${missing[@]}"
    exit 0
fi

scratch=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/harness-testflight.XXXXXX")
key_volume="$scratch/key"
work="$scratch/work"
key_path="$key_volume/AuthKey.p8"
export_log="$key_volume/xcodebuild.log"
device=
cleanup() {
    local status=$?
    if [[ "$device" == /dev/disk* ]]; then
        rm -f "$key_path" "$export_log" || true
        if ! sudo hdiutil detach "$device" -force >/dev/null 2>&1; then
            echo "Could not detach the TestFlight RAM volume. Leaving its mount point for runner cleanup." >&2
            rm -rf "$work"
            return "$(( status ? status : 1 ))"
        fi
    fi
    rm -rf "$scratch"
    return "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Xcode requires a .p8 path. Keep the key off persistent storage.
mkdir -p "$key_volume" "$work/tmp"
device=$(hdiutil attach -nomount ram://32768 | awk 'NR == 1 { print $1 }')
[[ "$device" == /dev/disk* ]]
sudo newfs_hfs "$device" >/dev/null
sudo mount -t hfs "$device" "$key_volume"
sudo chown "$(id -u)" "$key_volume"
chmod 700 "$key_volume"
key=${APP_STORE_CONNECT_API_KEY//$'\r'/}
printf '%s\n' "${key%$'\n'}" > "$key_path"
unset key

options="$work/ExportOptions.plist"
plutil -create xml1 "$options"
plutil -insert method -string app-store-connect "$options"
plutil -insert destination -string upload "$options"
plutil -insert signingStyle -string automatic "$options"
plutil -insert teamID -string "$APPLE_TEAM_ID" "$options"
plutil -insert testFlightInternalTestingOnly -bool YES "$options"

authentication=(
    -allowProvisioningUpdates -authenticationKeyPath "$key_path"
    -authenticationKeyID "$APP_STORE_CONNECT_KEY_ID"
    -authenticationKeyIssuerID "$APP_STORE_CONNECT_ISSUER_ID"
)
if (
    unset APPLE_TEAM_ID APP_STORE_CONNECT_KEY_ID APP_STORE_CONNECT_ISSUER_ID APP_STORE_CONNECT_API_KEY DOPPLER_TOKEN
    TMPDIR="$work/tmp" xcodebuild -exportArchive -archivePath "$archive" \
        -exportPath "$work/export" -exportOptionsPlist "$options" "${authentication[@]}"
) >"$export_log" 2>&1; then
    echo "Uploaded Agent Harness for TestFlight processing."
else
    status=$?
    echo "TestFlight export or upload failed. Redacted Xcode diagnostics follow." >&2
    if ! python3 -I "$(dirname "$0")/../../scripts/testflight_diagnostics.py" \
        "$export_log" "$work/tmp" >&2; then
        echo "Could not filter the Xcode diagnostics." >&2
    fi
    exit "$status"
fi
