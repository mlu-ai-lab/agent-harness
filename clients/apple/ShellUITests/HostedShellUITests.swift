import XCTest

final class HostedShellUITests: XCTestCase {
    // #439 and #440 run the same journey against the F1 local launcher.
    // Configure the server address in Settings, send a chat message and
    // approve the card. Stop the launcher and check the unreachable screen.
    #if os(macOS)
    @MainActor
    func test_F2_UI1_macHostedChatApprovalAndUnavailableScreen() throws {
        try launchShell()
        throw XCTSkip("F2-UI1 · #439: Hosted macOS shell pending")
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
