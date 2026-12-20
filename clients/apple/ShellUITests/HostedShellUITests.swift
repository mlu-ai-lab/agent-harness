import XCTest
#if os(macOS)
import Darwin
#endif

final class HostedShellUITests: XCTestCase {
    #if os(macOS)
    @MainActor
    func test_F2_UI1_macHostedChatApprovalAndUnavailableScreen() async throws {
        continueAfterFailure = false
        let pid = try XCTUnwrap(
            ProcessInfo.processInfo.environment["F1_LAUNCHER_PID"].flatMap { Int32($0) },
            "Use just test-mac-shell to start the F1 local launcher"
        )
        let address = "http://127.0.0.1:3000"

        let app = XCUIApplication()
        app.launch()
        app.typeKey(",", modifierFlags: .command)
        let field = app.textFields["server-address"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.click()
        field.typeKey("a", modifierFlags: .command)
        field.typeText(address)
        app.buttons["save-server-address"].click()
        app.typeKey("w", modifierFlags: .command)

        let web = app.webViews.firstMatch
        let send = web.buttons["Send"]
        XCTAssertTrue(send.waitForExistence(timeout: 45))
        let message = web.textViews.firstMatch
        XCTAssertTrue(message.exists)
        message.click()
        message.typeText("Publish the demo report")
        send.click()
        let approve = web.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 20))
        approve.click()
        XCTAssertTrue(web.staticTexts["The demo report is published."].waitForExistence(timeout: 20))
        web.links["Run history"].click()
        XCTAssertTrue(web.links["Open run"].firstMatch.waitForExistence(timeout: 20))

        guard pid > 1, kill(pid, SIGTERM) == 0 else {
            XCTFail("Could not stop the F1 local launcher")
            return
        }
        try await waitForLauncherToStop(address: address)
        app.terminate()
        XCTAssertTrue(app.wait(for: .notRunning, timeout: 10))
        app.launch() // Reopen using the saved address after both services stop.
        XCTAssertTrue(app.staticTexts["Server Unreachable"].waitForExistence(timeout: 20))
    }

    private func waitForLauncherToStop(address: String) async throws {
        let url = URL(string: address + "/healthz")!
        let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 2)
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(15))
        while clock.now < deadline {
            do {
                _ = try await URLSession.shared.data(for: request)
            } catch let error as URLError where error.code == .cannotConnectToHost {
                return
            }
            try await Task.sleep(for: .milliseconds(250))
        }
        throw FixtureError.launcherStillRunning
    }

    private enum FixtureError: Error {
        case launcherStillRunning
    }
    #elseif os(iOS)
    @MainActor
    func test_F2_UI2_iphoneHostedChatApprovalAndUnavailableScreen() throws {
        try launchShell()
        throw XCTSkip("F2-UI2 · #440: Hosted iPhone shell pending")
    }

    @MainActor
    func test_F2_UI3_notificationTapOpensItsRun() throws {
        try launchShell()
        // Simulate a notification for a run other than the one currently shown.
        // Tap it and verify the hosted view displays the destination run.
        throw XCTSkip("F2-UI3 · #441: Notification routing pending")
    }
    #endif

    @MainActor
    private func launchShell() throws {
        let app = XCUIApplication()
        app.launch()
        XCTAssertEqual(app.state, .runningForeground)
    }
}
