import SwiftUI
import UserNotifications

#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct RunDestination: Equatable, Sendable {
    private let occurrence = UUID()
    let thread: String
    let run: String

    init?(payload: [AnyHashable: Any]) {
        guard let thread = payload["thread_id"] as? String,
              let run = payload["run_id"] as? String,
              thread.range(of: #"^[A-Za-z0-9_-]{1,128}\z"#, options: .regularExpression) != nil,
              run.range(of: #"^[A-Za-z0-9_-]{1,128}\z"#, options: .regularExpression) != nil else { return nil }
        self.thread = thread
        self.run = run
    }

    func url(on server: URL) -> URL? {
        var address = URLComponents(url: server, resolvingAgainstBaseURL: false)
        address?.path = "/threads/\(thread)"
        address?.queryItems = [URLQueryItem(name: "run", value: run)]
        address?.fragment = nil
        return address?.url
    }
}

@MainActor
final class ShellNotifications: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    static let shared = ShellNotifications()
    @Published private(set) var deviceToken: String?
    @Published var destination: RunDestination?

    func start() {
        UNUserNotificationCenter.current().delegate = self
        Task { await registerIfAuthorized() }
    }

    func enable() async {
        if (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])) == true {
            register()
        }
    }

    private func registerIfAuthorized() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        if settings.authorizationStatus == .authorized {
            register()
        }
    }

    private func register() {
        #if os(macOS)
        NSApplication.shared.registerForRemoteNotifications()
        #else
        UIApplication.shared.registerForRemoteNotifications()
        #endif
    }

    func receivedToken(_ data: Data) {
        deviceToken = data.map { String(format: "%02x", $0) }.joined()
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completion([.banner, .list])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completion: @escaping () -> Void
    ) {
        if response.actionIdentifier == UNNotificationDefaultActionIdentifier,
           let destination = RunDestination(payload: response.notification.request.content.userInfo) {
            Task { @MainActor in ShellNotifications.shared.destination = destination }
        }
        completion()
    }
}

#if os(macOS)
@MainActor
final class ShellAppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        ShellNotifications.shared.start()
    }

    func application(_ application: NSApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        ShellNotifications.shared.receivedToken(token)
    }
}
#else
@MainActor
final class ShellAppDelegate: NSObject, UIApplicationDelegate {
    func application(
        _ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        ShellNotifications.shared.start()
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        ShellNotifications.shared.receivedToken(token)
    }
}
#endif
