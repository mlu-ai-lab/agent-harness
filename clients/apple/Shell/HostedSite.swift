import SwiftUI
import WebKit

@MainActor
struct HostedSite: View {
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
        page.reload()
        return page.webView
    }
}

@MainActor
private final class HostedPage: NSObject, ObservableObject, WKNavigationDelegate {
    let address: URL
    let webView = WKWebView()
    @Published private(set) var unavailable = false
    private var currentNavigation: WKNavigation?

    init(url: URL) {
        address = url
        super.init()
        webView.navigationDelegate = self
    }

    func reload() {
        if webView.url != nil, let navigation = webView.reloadFromOrigin() {
            currentNavigation = navigation
        } else {
            currentNavigation = webView.load(URLRequest(
                url: address, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15
            ))
        }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        currentNavigation = navigation
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if navigation === currentNavigation {
            unavailable = false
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
