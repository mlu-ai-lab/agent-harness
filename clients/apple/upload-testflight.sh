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
device=
cleanup() {
    if [[ -n "$device" ]]; then
        hdiutil detach "$device" -force >/dev/null 2>&1 || true
    fi
    rm -rf "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Xcode requires a .p8 path. Keep the key off persistent storage.
mkdir "$key_volume"
device=$(hdiutil attach -nomount ram://32768 | awk 'NR == 1 { print $1 }')
[[ "$device" == /dev/disk* ]]
sudo newfs_hfs "$device" >/dev/null
sudo mount -t hfs "$device" "$key_volume"
sudo chown "$(id -u)" "$key_volume"
chmod 700 "$key_volume"
key_path="$key_volume/AuthKey.p8"
printf '%s\n' "$APP_STORE_CONNECT_API_KEY" > "$key_path"
unset APP_STORE_CONNECT_API_KEY DOPPLER_TOKEN

options="$scratch/ExportOptions.plist"
plutil -create xml1 "$options"
plutil -insert method -string app-store-connect "$options"
plutil -insert destination -string upload "$options"
plutil -insert signingStyle -string automatic "$options"
plutil -insert teamID -string "$APPLE_TEAM_ID" "$options"
plutil -insert testFlightInternalTestingOnly -bool YES "$options"

# Xcode's verbose diagnostics can include credential arguments.
if ! xcodebuild -exportArchive -archivePath "$archive" \
    -exportPath "$scratch/export" -exportOptionsPlist "$options" \
    -allowProvisioningUpdates -authenticationKeyPath "$key_path" \
    -authenticationKeyID "$APP_STORE_CONNECT_KEY_ID" \
    -authenticationKeyIssuerID "$APP_STORE_CONNECT_ISSUER_ID" >/dev/null 2>&1; then
    echo "TestFlight export or upload failed. Check the app record and cloud signing access in App Store Connect." >&2
    exit 1
fi
echo "Uploaded Agent Harness for TestFlight processing."
