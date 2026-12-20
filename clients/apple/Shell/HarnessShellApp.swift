import SwiftUI

@main
struct HarnessShellApp: App {
    #if os(macOS)
    @AppStorage("harnessServerAddress") private var address = ""
    #endif

    private var mainWindow: some Scene {
        WindowGroup("Agent Harness") {
            #if os(macOS)
            if let url = ServerAddress.url(from: address) {
                HostedSite(url: url)
                    .id(url)
                    .frame(minWidth: 640, minHeight: 460)
            } else {
                ContentUnavailableView {
                    Label("Set Server Address", systemImage: "network")
                } description: {
                    Text("Enter the address of your Agent Harness web app.")
                } actions: {
                    SettingsLink { Text("Open Settings") }
                }
                .frame(minWidth: 420, minHeight: 260)
            }
            #else
            Color.clear
                .frame(minWidth: 300, minHeight: 200)
            #endif
        }
    }

    var body: some Scene {
        #if os(macOS)
        mainWindow.defaultSize(width: 850, height: 740)
        Settings {
            ServerSettings(address: $address)
        }
        #else
        mainWindow
        #endif
    }
}

#if os(macOS)
enum ServerAddress {
    static func url(from value: String) -> URL? {
        guard let parts = URLComponents(string: value.trimmingCharacters(in: .whitespacesAndNewlines)),
              let host = parts.host?.lowercased(), !host.isEmpty,
              parts.user == nil, parts.password == nil else { return nil }

        switch parts.scheme?.lowercased() {
        case "https":
            return parts.url
        case "http" where host == "localhost" || host == "127.0.0.1":
            return parts.url
        default:
            return nil
        }
    }
}

struct ServerSettings: View {
    @Binding var address: String
    @State private var draft = ""

    var body: some View {
        Form {
            TextField("Server address", text: $draft, prompt: Text("https://harness.example.com"))
                .accessibilityIdentifier("server-address")
            Button("Save") {
                if let url = ServerAddress.url(from: draft) {
                    address = url.absoluteString
                    draft = address
                }
            }
            .disabled(ServerAddress.url(from: draft) == nil)
            .accessibilityIdentifier("save-server-address")
            Text("Use HTTPS for a hosted server. Local development supports HTTP on localhost and 127.0.0.1.")
                .foregroundStyle(.secondary)
        }
        .padding()
        .frame(width: 460)
        .onAppear { draft = address }
    }
}
#endif
