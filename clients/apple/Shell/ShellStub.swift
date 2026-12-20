import SwiftUI

// Empty UI-test host. The app targets gain their hosted shell in #439 and #440.
@main
struct ShellStub: App {
    var body: some Scene {
        WindowGroup {
            Color.clear
                .frame(minWidth: 300, minHeight: 200)
        }
    }
}
