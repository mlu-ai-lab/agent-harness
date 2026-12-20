import SwiftUI
import WebKit

@MainActor
struct HostedSite: View {
    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject private var notifications = ShellNotifications.shared
    @StateObject private var page: HostedPage

    init(url: URL) {
        _page = StateObject(wrappedValue: HostedPage(url: url))
    }

    var body: some View {
        WebView(page: page)
            .opacity(page.unavailable ? 0 : 1)
            .accessibilityHidden(page.unavailable)
            .overlay {
                if page.unavailable {
                    ContentUnavailableView {
                        Label("Server Unreachable", systemImage: "network.slash")
                    } description: {
                        Text("Could not load \(page.address.absoluteString). Check your connection or update the server address.")
                    } actions: {
                        Button("Retry", action: page.reload)
                        #if os(macOS)
                        SettingsLink { Text("Open Settings") }
                        #endif
                    }
                }
            }
            .toolbar {
                #if os(macOS)
                Button("Reload", systemImage: "arrow.clockwise", action: page.reload)
                .keyboardShortcut("r", modifiers: .command)
                #else
                ToolbarItem(placement: .topBarLeading) {
                    Button("Reload", systemImage: "arrow.clockwise", action: page.reload)
                }
                #endif
            }
            .onChange(of: notifications.destination, initial: true) { _, destination in
                if let url = destination?.url(on: page.address) {
                    page.open(url)
                    notifications.destination = nil
                }
            }
            .onChange(of: notifications.deviceToken, initial: true) { _, token in
                page.registerDevice(token: token)
            }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active {
                    page.registerDevice(token: notifications.deviceToken)
                }
            }
    }
}

#if os(macOS)
private typealias PlatformViewRepresentable = NSViewRepresentable
#else
private typealias PlatformViewRepresentable = UIViewRepresentable
#endif

private struct WebView: PlatformViewRepresentable {
    let page: HostedPage

    #if os(macOS)
    func makeNSView(context: Context) -> WKWebView {
        makeWebView()
    }

    func updateNSView(_ webView: WKWebView, context: Context) {}
    #else
    func makeUIView(context: Context) -> WKWebView {
        makeWebView()
    }

    func updateUIView(_ webView: WKWebView, context: Context) {}
    #endif

    private func makeWebView() -> WKWebView {
        page.loadIfNeeded()
        return page.webView
    }
}

@MainActor
private final class HostedPage: NSObject, ObservableObject, WKNavigationDelegate {
    let address: URL
    let webView = WKWebView()
    @Published private(set) var unavailable = false
    private var currentNavigation: WKNavigation?
    private var target: URL
    private var token: String?

    init(url: URL) {
        address = url
        target = url
        super.init()
        webView.navigationDelegate = self
    }

    func reload() {
        if let current = webView.url, (!unavailable || current == target),
           let navigation = webView.reloadFromOrigin() {
            currentNavigation = navigation
        } else {
            open(target)
        }
    }

    func loadIfNeeded() {
        if currentNavigation == nil {
            reload()
        }
    }

    func open(_ url: URL) {
        target = url
        currentNavigation = webView.load(URLRequest(
            url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15
        ))
    }

    func registerDevice(token: String?) {
        self.token = token
        guard let token, webView.url != nil else { return }
        #if os(macOS)
        let platform = "macos"
        #else
        let platform = "ios"
        #endif
        // Reuse the web view's verified session. Compare origins inside the same
        // frame that sends the request, including after cross-origin navigation.
        webView.callAsyncJavaScript(
            """
            const origin = new URL(server).origin;
            if (location.origin === origin) {
                await fetch(new URL("/api/harness/notifications/devices", origin), {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({device_token: token, platform}),
                    redirect: "error",
                });
            }
            """,
            arguments: ["server": address.absoluteString, "token": token, "platform": platform],
            in: nil, in: .defaultClient, completionHandler: nil
        )
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        currentNavigation = navigation
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if navigation === currentNavigation {
            unavailable = false
            target = webView.url ?? target
            registerDevice(token: token)
        }
    }

    func webView(
        _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        didFail(navigation, error: error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        didFail(navigation, error: error)
    }

    private func didFail(_ navigation: WKNavigation?, error: Error) {
        let failure = error as NSError
        guard navigation === currentNavigation,
              !(failure.domain == NSURLErrorDomain && failure.code == NSURLErrorCancelled) else { return }
        unavailable = true
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse
    ) async -> WKNavigationResponsePolicy {
        if navigationResponse.isForMainFrame,
           let response = navigationResponse.response as? HTTPURLResponse,
           [502, 503, 504].contains(response.statusCode) {
            unavailable = true
            return .cancel
        }
        return .allow
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        unavailable = true
    }
}
