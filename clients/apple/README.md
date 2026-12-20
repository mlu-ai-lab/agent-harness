# Agent Harness for macOS

Open `HarnessShell.xcodeproj` in Xcode and run the **HarnessShell-macOS** scheme.
Open **Settings** (⌘,) and save the address of the web app. The app remembers the
address across launches. For local development with [the F1 launcher](../web/README.md#run-locally),
use `http://127.0.0.1:3000`. Use HTTPS for a hosted server.

Chat, approval cards, agent controls and run history load from the web app.
Use the toolbar's **Reload** button to refresh the page. If the app can't reach
the server, select **Retry** or update the address in **Settings**.

## Run the Mac UI test

Install Xcode 16.4, Node.js 22, `uv` and `just`. Run from the repository root
with local ports 3000 and 8123 free. The recipe starts the F1 launcher and
passes its process ID to XCTest so the test can reproduce a real outage.

```sh
just setup
npm --prefix clients/web ci
just test-mac-shell
```
