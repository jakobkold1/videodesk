import AppKit
import Foundation
import SwiftUI

struct SetupStatus {
    var running = false
    var done = false
    var failed = false
    var headline = "Klar til opsætning af Video Desk"
    var detail = "Klik på knappen herunder for at sætte Video Desk op til Claude Desktop — helt uden Terminal og Homebrew."
    var checks: [String] = []
    var inboxPath: String = ""
}

@MainActor
final class SetupModel: ObservableObject {
    @Published var status = SetupStatus()

    func runSetup() {
        status.running = true
        status.done = false
        status.failed = false
        status.headline = "Opsætter Video Desk…"
        status.detail = "Klargør mappe, skrivebeskytter .instructions og forbinder Claude Desktop MCP."
        status.checks = []

        Task.detached(priority: .userInitiated) {
            do {
                let result = try Self.performSetup()
                await MainActor.run {
                    self.status.running = false
                    self.status.done = true
                    self.status.failed = false
                    self.status.headline = "Klar! Genstart Claude Desktop"
                    self.status.detail = "Drop din video og en .md-fil med dine ønsker i Indbakke-mappen, og bed Claude om at klippe den."
                    self.status.checks = result.checks
                    self.status.inboxPath = result.inboxPath
                }
            } catch {
                await MainActor.run {
                    self.status.running = false
                    self.status.done = false
                    self.status.failed = true
                    self.status.headline = "Opsætning fejlede"
                    self.status.detail = error.localizedDescription
                }
            }
        }
    }

    func openInbox() {
        let target = status.inboxPath.isEmpty
            ? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads/Video Desk/Indbakke").path
            : status.inboxPath
        NSWorkspace.shared.open(URL(fileURLWithPath: target))
    }

    private struct SetupOutcome: Sendable {
        let checks: [String]
        let inboxPath: String
    }

    nonisolated private static func runProcess(_ executable: String, _ args: [String], env: [String: String]? = nil) throws -> (Int32, String, String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = args
        if let env = env {
            proc.environment = env
        }
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        try proc.run()
        proc.waitUntilExit()
        let out = String(data: outPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let err = String(data: errPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        return (proc.terminationStatus, out, err)
    }

    nonisolated private static func performSetup() throws -> SetupOutcome {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let targetRoot = home.appendingPathComponent("Downloads/Video Desk", isDirectory: true)
        let targetInstructions = targetRoot.appendingPathComponent(".instructions", isDirectory: true)
        let targetInbox = targetRoot.appendingPathComponent("Indbakke", isDirectory: true)

        let appParent = Bundle.main.bundleURL.deletingLastPathComponent().standardizedFileURL
        let sourceInstructions = appParent.appendingPathComponent(".instructions", isDirectory: true)
        let sourceInbox = appParent.appendingPathComponent("Indbakke", isDirectory: true)

        var checks: [String] = []

        try fm.createDirectory(at: targetRoot, withIntermediateDirectories: true)
        try fm.createDirectory(at: targetInbox, withIntermediateDirectories: true)

        // If launched outside ~/Downloads/Video Desk, sync .instructions and example brief into ~/Downloads/Video Desk
        if sourceInstructions.path != targetInstructions.path {
            guard fm.fileExists(atPath: sourceInstructions.path) else {
                throw NSError(
                    domain: "VideoDeskSetup",
                    code: 1,
                    userInfo: [NSLocalizedDescriptionKey: "Kunne ikke finde .instructions-mappen ved siden af appen. Pak hele VideoDesk-macOS-arm64.zip ud først."]
                )
            }
            if fm.fileExists(atPath: targetInstructions.path) {
                _ = try? runProcess("/bin/chmod", ["-R", "u+w", targetInstructions.path])
                try fm.removeItem(at: targetInstructions)
            }
            try fm.copyItem(at: sourceInstructions, to: targetInstructions)
            checks.append("Kopierede .instructions til ~/Downloads/Video Desk/.instructions")
        } else {
            guard fm.fileExists(atPath: targetInstructions.path) else {
                throw NSError(
                    domain: "VideoDeskSetup",
                    code: 2,
                    userInfo: [NSLocalizedDescriptionKey: "~/Downloads/Video Desk/.instructions mangler."]
                )
            }
            checks.append("Bekræftede ~/Downloads/Video Desk/.instructions")
        }

        // Copy example brief into Indbakke if not present
        let srcExample = sourceInbox.appendingPathComponent("OENSKER_EKSEMPEL.md")
        let dstExample = targetInbox.appendingPathComponent("OENSKER_EKSEMPEL.md")
        if fm.fileExists(atPath: srcExample.path) && !fm.fileExists(atPath: dstExample.path) {
            try fm.copyItem(at: srcExample, to: dstExample)
        }
        checks.append("Klargjorde Indbakke til videoer og danske .md-ønskelister")

        // Clear macOS quarantine attribute on bundled tools so Gatekeeper never blocks ffmpeg/whisper/python
        _ = try? runProcess("/bin/chmod", ["-R", "u+w", targetInstructions.path])
        _ = try? runProcess("/usr/bin/xattr", ["-dr", "com.apple.quarantine", targetInstructions.path])

        // Ensure bundled binaries & scripts remain executable before read-only lock
        let execPaths = [
            targetInstructions.appendingPathComponent("mcp_server.py").path,
            targetInstructions.appendingPathComponent("cli.py").path,
            targetInstructions.appendingPathComponent("videodesk").path,
            targetInstructions.appendingPathComponent("bin/ffmpeg").path,
            targetInstructions.appendingPathComponent("bin/ffprobe").path,
            targetInstructions.appendingPathComponent("bin/whisper-cli").path,
            targetInstructions.appendingPathComponent("python/bin/python3.12").path,
            targetInstructions.appendingPathComponent("python/bin/python3").path,
        ]
        for p in execPaths where fm.fileExists(atPath: p) {
            _ = try? runProcess("/bin/chmod", ["a+rx", p])
        }

        // Lock .instructions read-only so neither user nor Claude can edit rules/scripts by mistake
        _ = try runProcess("/bin/chmod", ["-R", "a-w", targetInstructions.path])
        checks.append("Låste .instructions som skrivebeskyttet (read-only)")

        // Pick bundled standalone Python (zero Xcode/Homebrew dependency), fallback to /usr/bin/python3
        let bundledPython = targetInstructions.appendingPathComponent("python/bin/python3.12").path
        let pythonExec = fm.isExecutableFile(atPath: bundledPython) ? bundledPython : "/usr/bin/python3"
        let mcpScript = targetInstructions.appendingPathComponent("mcp_server.py").path

        // Register MCP server in Claude Desktop config cleanly (preserving existing MCP servers)
        let claudeDir = home.appendingPathComponent("Library/Application Support/Claude", isDirectory: true)
        try fm.createDirectory(at: claudeDir, withIntermediateDirectories: true)
        let configURL = claudeDir.appendingPathComponent("claude_desktop_config.json")

        var rootObj: [String: Any] = [:]
        if fm.fileExists(atPath: configURL.path),
           let data = try? Data(contentsOf: configURL),
           let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            rootObj = parsed
        }
        var servers = (rootObj["mcpServers"] as? [String: Any]) ?? [:]
        servers["videodesk"] = [
            "command": pythonExec,
            "args": ["-I", mcpScript],
        ]
        rootObj["mcpServers"] = servers

        let encoded = try JSONSerialization.data(withJSONObject: rootObj, options: [.prettyPrinted, .sortedKeys])
        try encoded.write(to: configURL, options: .atomic)
        checks.append("Registrerede videodesk MCP-server i Claude Desktop")

        // Verify bundled tools & Danish Whisper model via `cli.py doctor`
        let cliScript = targetInstructions.appendingPathComponent("cli.py").path
        let (code, stdout, stderr) = try runProcess(
            pythonExec,
            ["-I", cliScript, "doctor"],
            env: ["PATH": "/usr/bin:/bin", "HOME": home.path]
        )
        if code != 0 {
            throw NSError(
                domain: "VideoDeskSetup",
                code: 3,
                userInfo: [NSLocalizedDescriptionKey: "Verifikation af værktøjer fejlede: \(stderr.isEmpty ? stdout : stderr)"]
            )
        }
        if let jsonData = stdout.data(using: .utf8),
           let doc = try? JSONSerialization.jsonObject(with: jsonData) as? [String: Any] {
            let danishOK = (doc["danish_asr_ready"] as? Bool) ?? false
            let bundledOK = (doc["bundled_zero_homebrew"] as? Bool) ?? false
            checks.append(bundledOK ? "Indbygget ffmpeg, ffprobe og whisper-cli verificeret (nul Homebrew)" : "ffmpeg og ffprobe verificeret")
            checks.append(danishOK ? "Dansk Whisper-model (large-v3-turbo) er klar lokalt" : "Bemærk: dansk Whisper-model ikke fundet i .instructions/models/")
        }

        return SetupOutcome(checks: checks, inboxPath: targetInbox.path)
    }
}

struct ContentView: View {
    @StateObject private var model = SetupModel()

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                Image(systemName: model.status.failed ? "exclamationmark.triangle.fill" : (model.status.done ? "checkmark.circle.fill" : "film"))
                    .font(.system(size: 30))
                    .foregroundStyle(model.status.failed ? .red : (model.status.done ? .green : .primary))
                VStack(alignment: .leading, spacing: 4) {
                    Text("Video Desk")
                        .font(.title2.weight(.semibold))
                    Text(model.status.headline)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }

            Text(model.status.detail)
                .font(.body)
                .fixedSize(horizontal: false, vertical: true)

            if !model.status.checks.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(model.status.checks, id: \.self) { item in
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "checkmark")
                                .font(.caption.weight(.bold))
                                .foregroundStyle(.green)
                                .padding(.top, 3)
                            Text(item)
                                .font(.callout)
                        }
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
            }

            Spacer(minLength: 4)

            HStack {
                if model.status.done {
                    Button("Åbn Indbakke i Finder") {
                        model.openInbox()
                    }
                    .buttonStyle(.borderedProminent)
                    Button("Luk") {
                        NSApp.terminate(nil)
                    }
                } else {
                    Button(model.status.running ? "Opsætter…" : "Opsæt Video Desk til Claude") {
                        model.runSetup()
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.status.running)
                }
            }
        }
        .padding(24)
        .frame(width: 480, height: 360)
    }
}

@main
struct VideoDeskSetupApp: App {
    var body: some Scene {
        WindowGroup {
            ContentView()
        }
        .windowResizability(.contentSize)
    }
}
