# Agent Harness for Mac and iPhone

Open `HarnessShell.xcodeproj` in Xcode and run **HarnessShell-macOS** or
**HarnessShell-iOS**. On the Mac, open **Settings** (⌘,). On the iPhone, tap the
gear. Save the address of the web app. Both apps remember it across launches.
For local development on the Mac or in the iPhone simulator, use
`http://127.0.0.1:3000` with [the F1 launcher](../web/README.md#run-locally).
Use HTTPS for a hosted server.

Chat, approval cards, agent controls and run history load from the web app.
Use **Reload** to refresh the page. If the app can't reach the server, select
**Retry** or update the address in **Settings**. For a host configured to send
Apple push, choose **Enable Notifications** in the shell's settings and allow
alerts. Tapping an alert opens its run. See the [Mac mini guide](../../docs/learn/mac-mini.md#enable-run-notifications) for host configuration.

## Run the UI tests

Select Xcode 16.4 and install Node.js 22, `uv`, `just` and `jq`. Install the
iOS 18.6 runtime with an iPhone 16 simulator. Run from the repository root with
local ports 3000 and 8123 free. Each recipe starts its own scripted F1 launcher
so XCTest can exercise chat, approval and a real outage.

```sh
just setup
npm --prefix clients/web ci
just test-mac-shell
just test-iphone-shell
```

## Upload to TestFlight

1. In the paid Apple Developer account, register the explicit iOS bundle ID
   `com.agentharness.harnessshell-ios` with the Push Notifications capability
   enabled. Create an iOS app record for it in
   App Store Connect. Create a **team** App Store Connect API key with access
   to the app and cloud-managed distribution signing.
2. In Doppler project `agent-harness`, config `ci`, set all four values.

   | Secret | Value |
   | --- | --- |
   | `APPLE_TEAM_ID` | Apple Developer Team ID |
   | `APP_STORE_CONNECT_KEY_ID` | App Store Connect API key ID |
   | `APP_STORE_CONNECT_ISSUER_ID` | App Store Connect API issuer ID |
   | `APP_STORE_CONNECT_API_KEY` | Raw multiline contents of the downloaded `.p8` |

   The workflow uses the existing read-only GitHub `DOPPLER_TOKEN` to access
   that config. Provide the Apple values in Doppler.
3. In GitHub **Actions**, run **TestFlight** on `main`. It builds a device
   archive with Xcode 26.3. The signing and upload step lists any Apple
   secrets that are empty or set to `REPLACE_ME` and skips the upload.
   With all four values set, Xcode signs the export using Apple's
   cloud-managed distribution certificate and uploads an internal testing
   build. A missing Doppler token skips the workflow steps that need it.
   On failure, the step prints redacted Xcode export and upload errors.
   If App Store Connect reports a missing app record, check that it uses
   `com.agentharness.harnessshell-ios` under the same Apple team as the API key.
4. Once Apple finishes processing the build, complete any export compliance
   questions in App Store Connect. Add the build to an internal testing group
   and install it from TestFlight. Open the gear in the iPhone app and set
   your hosted web app's HTTPS address.

[Apple's cloud-signing walkthrough](https://developer.apple.com/videos/play/wwdc2021/10204/)
shows how to set up the team key and grant signing access.
