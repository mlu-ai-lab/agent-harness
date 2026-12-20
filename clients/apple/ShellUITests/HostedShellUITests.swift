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
        let message = web.textViews["Message"]
        XCTAssertTrue(message.exists)
        // The textarea can be visible before WebKit gives it keyboard focus.
        let focusedMessage = web.textViews.matching(
            NSPredicate(format: "hasKeyboardFocus == true")
        )["Message"]
        message.click()
        if !focusedMessage.waitForExistence(timeout: 3) {
            message.click()
        }
        guard focusedMessage.waitForExistence(timeout: 10) else {
            XCTFail("Clicking Message did not give it keyboard focus")
            return
        }
        let request = "Publish the demo report"
        // WebKit can take focus while the app is still hydrating the composer.
        // Replace an incomplete draft before submitting anything.
        for attempt in 0..<3 {
            if attempt > 0 {
                if !focusedMessage.exists {
                    message.click()
                    XCTAssertTrue(focusedMessage.waitForExistence(timeout: 10))
                }
                app.typeKey("a", modifierFlags: .command)
            }
            app.typeText(request)
            let acceptedDraft = XCTNSPredicateExpectation(
                predicate: NSPredicate { _, _ in
                    message.value as? String == request && send.isEnabled
                },
                object: nil
            )
            if XCTWaiter.wait(for: [acceptedDraft], timeout: 5) == .completed {
                break
            }
        }
        XCTAssertEqual(message.value as? String, request)

        let ready = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "enabled == true AND hittable == true"), object: send
        )
        guard XCTWaiter.wait(for: [ready], timeout: 15) == .completed else {
            XCTFail("The web app did not enable Send after entering the message")
            return
        }
        send.click()
        let approve = web.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 20))
        approve.click()
        let published = web.staticTexts.containing(
            NSPredicate(format: "value CONTAINS %@", "The demo report is published.")
        ).firstMatch
        XCTAssertTrue(published.waitForExistence(timeout: 20))
        web.links["Run history"].click()
        XCTAssertTrue(web.links["Open run"].firstMatch.waitForExistence(timeout: 20))

        guard pid > 1, kill(pid, SIGTERM) == 0 else {
            XCTFail("Could not stop the F1 local launcher")
            return
        }
        try await waitForLauncherToStop(address: address)
        app.typeKey("r", modifierFlags: .command)
        XCTAssertTrue(app.buttons["Retry"].waitForExistence(timeout: 20))
    }
    #elseif os(iOS)
    @MainActor
    func test_F2_UI2_iphoneHostedChatApprovalAndUnavailableScreen() async throws {
        continueAfterFailure = false
        let port = try XCTUnwrap(
            ProcessInfo.processInfo.environment["F1_LAUNCHER_CONTROL_PORT"].flatMap(UInt16.init),
            "Use just test-iphone-shell to start the F1 local launcher"
        )
        let address = "http://127.0.0.1:3000"
        let app = XCUIApplication()
        app.launch()
        let settings = app.buttons["server-settings"]
        XCTAssertTrue(settings.waitForExistence(timeout: 10))
        settings.tap()
        let field = app.textFields["server-address"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        if field.value as? String != address {
            field.tap()
            let current = field.value as? String ?? ""
            if current != field.placeholderValue {
                field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: current.count))
            }
            field.typeText(address)
        }
        app.buttons["save-server-address"].tap()
        app.buttons["Done"].tap()

        let web = app.webViews.firstMatch
        let send = web.buttons["Send"]
        let retry = app.buttons["Retry"]
        let opened = XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in send.exists || retry.exists }, object: nil
        )
        guard XCTWaiter.wait(for: [opened], timeout: 45) == .completed else {
            XCTFail("The shell did not load the hosted page")
            return
        }
        if retry.exists {
            // WebKit can report a transient failure on a cold simulator.
            retry.tap()
        }
        guard send.waitForExistence(timeout: 45) else {
            XCTFail("The shell did not open the hosted chat")
            return
        }
        let message = web.textViews["Message"]
        XCTAssertTrue(message.exists)
        let keyboard = app.keyboards.firstMatch
        guard keyboard.waitForNonExistence(timeout: 10) else {
            XCTFail("The server address keyboard did not dismiss")
            return
        }
        message.tap()
        if !keyboard.waitForExistence(timeout: 5) {
            message.tap()
        }
        guard keyboard.waitForExistence(timeout: 10) else {
            XCTFail("Tapping Message did not open the keyboard")
            return
        }
        let request = "Publish the demo report"
        app.typeText(request)
        XCTAssertEqual(message.value as? String, request)
        let done = app.buttons["Done"]
        if done.exists {
            done.tap()
        }
        let ready = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "enabled == true AND hittable == true"), object: send
        )
        guard XCTWaiter.wait(for: [ready], timeout: 45) == .completed else {
            XCTFail("The web app did not enable Send after entering the message")
            return
        }
        send.tap()
        let approve = web.buttons["Approve"]
        guard approve.waitForExistence(timeout: 45) else {
            XCTFail("The submitted report did not reach its approval card")
            return
        }
        approve.tap()
        let reply = "The demo report is published."
        let published = web.staticTexts.containing(
            NSPredicate(format: "label CONTAINS %@ OR value CONTAINS %@", reply, reply)
        ).firstMatch
        guard published.waitForExistence(timeout: 45) else {
            XCTFail("The web app did not confirm the approved report")
            return
        }

        var stop = URLRequest(url: try XCTUnwrap(URL(string: "http://127.0.0.1:\(port)/stop")))
        stop.httpMethod = "POST"
        let (_, response) = try await URLSession.shared.data(for: stop)
        XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 204)
        try await waitForLauncherToStop(address: address)
        app.buttons["Reload"].tap()
        XCTAssertTrue(app.staticTexts["Server Unreachable"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["Retry"].exists)
    }

    @MainActor
    func test_ApprovalNotification_F2_UI3_opensItsRun() async throws {
        continueAfterFailure = false
        let address = "http://127.0.0.1:3000"
        let control = try XCTUnwrap(ProcessInfo.processInfo.environment["F1_LAUNCHER_CONTROL_PORT"])
        let thread = try await post(address + "/api/harness/threads", [:])
        let threadID = try XCTUnwrap(thread["thread_id"])
        let started = try await post(address + "/api/harness/threads/\(threadID)/runs", [
            "agent": "lead", "task": "Publish the demo report",
        ])
        let runID = try XCTUnwrap(started["run_id"])

        let app = XCUIApplication()
        app.launch()
        app.buttons["server-settings"].tap()
        let field = app.textFields["server-address"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        if field.value as? String != address {
            field.tap()
            let value = field.value as? String ?? ""
            if value != field.placeholderValue {
                field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: value.count))
            }
            field.typeText(address)
            app.buttons["save-server-address"].tap()
        }
        app.buttons["enable-notifications"].tap()
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let allow = springboard.alerts.buttons["Allow"]
        if allow.waitForExistence(timeout: 6) {
            allow.tap()
        }
        app.buttons["Done"].tap()
        let web = app.webViews.firstMatch
        let send = web.buttons["Send"]
        let retry = app.buttons["Retry"]
        let loaded = XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in send.exists || retry.exists }, object: nil
        )
        XCTAssertEqual(XCTWaiter.wait(for: [loaded], timeout: 45), .completed)
        if retry.exists { retry.tap() }
        XCTAssertTrue(send.waitForExistence(timeout: 45))
        XCTAssertFalse(web.buttons["Approve"].exists)

        XCUIDevice.shared.press(.home)
        _ = try await post("http://127.0.0.1:\(control)/push", [
            "thread_id": threadID, "run_id": runID,
        ])
        let alert = springboard.staticTexts["A run needs your approval."].firstMatch
        if !alert.waitForExistence(timeout: 4) {
            let top = springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.25, dy: 0.01))
            let middle = springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.25, dy: 0.55))
            top.press(forDuration: 0.05, thenDragTo: middle)
        }
        XCTAssertTrue(alert.waitForExistence(timeout: 10))
        alert.tap()
        XCTAssertTrue(web.staticTexts[runID].waitForExistence(timeout: 45))
        XCTAssertTrue(web.buttons["Approve"].waitForExistence(timeout: 45))
    }

    private func post(_ path: String, _ body: [String: String]) async throws -> [String: String] {
        var request = URLRequest(url: try XCTUnwrap(URL(string: path)))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(body)
        let (data, response) = try await URLSession.shared.data(for: request)
        let status = try XCTUnwrap((response as? HTTPURLResponse)?.statusCode)
        XCTAssertTrue((200...299).contains(status), String(decoding: data, as: UTF8.self))
        if status == 204 { return [:] }
        return try JSONDecoder().decode([String: String].self, from: data)
    }
    #endif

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

}
