import SwiftUI

@main
struct HarnessShellApp: App {
    @AppStorage("harnessServerAddress") private var address = ""
    #if os(macOS)
    @NSApplicationDelegateAdaptor(ShellAppDelegate.self) private var appDelegate
    #else
    @UIApplicationDelegateAdaptor(ShellAppDelegate.self) private var appDelegate
    @State private var showingSettings = false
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
            NavigationStack {
                Group {
                    if let url = ServerAddress.url(from: address) {
                        HostedSite(url: url)
                            .id(url)
                    } else {
                        ContentUnavailableView(
                            "Set Server Address", systemImage: "network",
                            description: Text("Enter the address of your Agent Harness web app in Settings.")
                        )
                    }
                }
                .navigationTitle("Agent Harness")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("Settings", systemImage: "gearshape") {
                            showingSettings = true
                        }
                        .accessibilityIdentifier("server-settings")
                    }
                }
            }
            .sheet(isPresented: $showingSettings) {
                NavigationStack {
                    ServerSettings(address: $address)
                        .navigationTitle("Server Settings")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .confirmationAction) {
                                Button("Done") { showingSettings = false }
                            }
                        }
                }
            }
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
                #if os(iOS)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                #endif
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
            Button("Enable Notifications") {
                Task { await ShellNotifications.shared.enable() }
            }
            .accessibilityIdentifier("enable-notifications")
        }
        #if os(macOS)
        .padding()
        .frame(width: 460)
        #endif
        .onAppear { draft = address }
    }
}
