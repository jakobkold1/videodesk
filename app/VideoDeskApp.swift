import AppKit
import Foundation
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Models

struct GDriveStatus: Decodable, Sendable {
    let has_oauth_client: Bool
    let connected: Bool
    let email: String?
    let needs_relogin: Bool
}

struct ClaudeStatus: Decodable, Sendable {
    let installed: Bool
    let authenticated: Bool
    let binary: String?
    let account: String?
    let note: String?
}

struct RenderedClipSummary: Identifiable, Decodable, Sendable {
    let index: Int
    let title: String
    let slug: String
    let qa_passed: Bool
    var id: Int { index }
}

struct JobResult: Decodable, Sendable {
    let ok: Bool
    let episode_id: String
    let export_dir: String
    let clip_count: Int
    let all_qa_passed: Bool
    let clips: [RenderedClipSummary]
    let claude_summary: String?
}

// MARK: - Runtime Bridge

enum RuntimePaths {
    nonisolated static func instructionsDir() -> URL {
        if let res = Bundle.main.resourceURL?.appendingPathComponent(".instructions", isDirectory: true),
           FileManager.default.fileExists(atPath: res.path) {
            return res
        }
        // Fallback when running outside .app bundle during development
        let appParent = Bundle.main.bundleURL.deletingLastPathComponent()
        let sibling = appParent.appendingPathComponent(".instructions", isDirectory: true)
        if FileManager.default.fileExists(atPath: sibling.path) {
            return sibling
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads/Video Desk/.instructions", isDirectory: true)
    }

    nonisolated static func pythonExecutable() -> String {
        let bundled = instructionsDir().appendingPathComponent("python/bin/python3.12").path
        if FileManager.default.isExecutableFile(atPath: bundled) {
            return bundled
        }
        return "/usr/bin/python3"
    }

    nonisolated static func cliScript() -> String {
        instructionsDir().appendingPathComponent("cli.py").path
    }

    nonisolated static func cleanEnv() -> [String: String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return [
            "HOME": home,
            "PATH": "\(home)/.local/bin:\(home)/.claude/local:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "LC_ALL": "en_US.UTF-8",
            "LANG": "en_US.UTF-8",
        ]
    }
}

// MARK: - ViewModel

@MainActor
final class VideoDeskModel: ObservableObject {
    @Published var gdrive = GDriveStatus(has_oauth_client: false, connected: false, email: nil, needs_relogin: false)
    @Published var claude = ClaudeStatus(installed: false, authenticated: false, binary: nil, account: nil, note: nil)

    @Published var videoInput: String = ""
    @Published var wishesText: String = ""
    @Published var wishesFile: String = ""

    @Published var connectingDrive = false
    @Published var connectingClaude = false
    @Published var claudeConnectLabel = ""

    @Published var isRunning = false
    @Published var progressValue: Double = 0.0
    @Published var progressMessage: String = ""
    @Published var errorBanner: String? = nil
    @Published var completedResult: JobResult? = nil

    private var activeProcess: Process? = nil

    var videoIsDriveLink: Bool {
        let lower = videoInput.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return lower.contains("drive.google.com") || lower.contains("docs.google.com")
    }

    var canLaunchWorker: Bool {
        guard !isRunning else { return false }
        let trimmed = videoInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        if videoIsDriveLink && !gdrive.connected { return false }
        if !claude.authenticated { return false }
        return true
    }

    var blockedReason: String? {
        if isRunning { return nil }
        let trimmed = videoInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !claude.authenticated {
            return "Forbind Claude øverst for at starte klipning."
        }
        if trimmed.isEmpty {
            return "Indsæt et Google Drive-link eller vælg en videofil."
        }
        if videoIsDriveLink && !gdrive.connected {
            return "Forbind Google Drive øverst for at hente det private link."
        }
        return nil
    }

    func bootstrap() {
        Task.detached(priority: .userInitiated) {
            // Best-effort clear quarantine on bundled tools so macOS never blocks ffmpeg/whisper/python
            let instPath = RuntimePaths.instructionsDir().path
            _ = try? Self.runRaw("/usr/bin/xattr", ["-dr", "com.apple.quarantine", instPath])
            await self.refreshConnections()
        }
    }

    func refreshConnections() async {
        let gd = await Task.detached(priority: .userInitiated) { Self.fetchGDriveStatus() }.value
        let cl = await Task.detached(priority: .userInitiated) { Self.fetchClaudeStatus() }.value
        self.gdrive = gd
        self.claude = cl
    }

    func connectGoogleDrive() {
        errorBanner = nil
        if !gdrive.has_oauth_client {
            pickOAuthClientFileAndLogin()
            return
        }
        startGoogleLogin()
    }

    func pickOAuthClientFileAndLogin() {
        let panel = NSOpenPanel()
        panel.title = "Vælg Google OAuth JSON-fil"
        panel.message = "Vælg Desktop OAuth-klientfilen (google_oauth_client.json) fra Google Cloud Console."
        panel.allowedContentTypes = [.json]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }

        connectingDrive = true
        Task.detached(priority: .userInitiated) {
            do {
                _ = try Self.runCLI(["gdrive-import-client", url.path])
                await MainActor.run { self.connectingDrive = false }
                await self.refreshConnections()
                await MainActor.run { self.startGoogleLogin() }
            } catch {
                await MainActor.run {
                    self.connectingDrive = false
                    self.errorBanner = error.localizedDescription
                }
            }
        }
    }

    private func startGoogleLogin() {
        connectingDrive = true
        errorBanner = nil
        Task.detached(priority: .userInitiated) {
            do {
                _ = try Self.runCLI(["gdrive-login"])
                await self.refreshConnections()
                await MainActor.run { self.connectingDrive = false }
            } catch {
                await MainActor.run {
                    self.connectingDrive = false
                    self.errorBanner = error.localizedDescription
                }
            }
        }
    }

    func disconnectGoogleDrive() {
        Task.detached(priority: .userInitiated) {
            _ = try? Self.runCLI(["gdrive-logout"])
            await self.refreshConnections()
        }
    }

    func connectClaude() {
        connectingClaude = true
        errorBanner = nil
        claudeConnectLabel = claude.installed ? "Åbner Claude-login i browser…" : "Installerer Claude CLI (én gang)…"
        Task.detached(priority: .userInitiated) {
            do {
                if await !self.claude.installed {
                    _ = try Self.runCLI(["claude-install"])
                    await MainActor.run { self.claudeConnectLabel = "Åbner Claude-login i browser…" }
                }
                _ = try Self.runCLI(["claude-login"])
                await self.refreshConnections()
                await MainActor.run {
                    self.connectingClaude = false
                    self.claudeConnectLabel = ""
                }
            } catch {
                await MainActor.run {
                    self.connectingClaude = false
                    self.claudeConnectLabel = ""
                    self.errorBanner = error.localizedDescription
                }
            }
        }
    }

    func pickLocalVideo() {
        let panel = NSOpenPanel()
        panel.title = "Vælg videofil"
        panel.allowedContentTypes = [.movie, .mpeg4Movie, .quickTimeMovie, .audio]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url {
            videoInput = url.path
            errorBanner = nil
        }
    }

    func pickWishesFile() {
        let panel = NSOpenPanel()
        panel.title = "Vælg dansk .md-fil med ønsker"
        panel.allowedContentTypes = [.plainText, .text]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url {
            wishesFile = url.path
        }
    }

    func handleFileDrop(_ urls: [URL]) {
        for url in urls {
            let ext = url.pathExtension.lowercased()
            if ["mp4", "mov", "m4v", "mkv", "m4a", "mp3", "wav"].contains(ext) {
                videoInput = url.path
                errorBanner = nil
            } else if ["md", "txt"].contains(ext) {
                wishesFile = url.path
            }
        }
    }

    func startWorker() {
        guard canLaunchWorker else { return }
        errorBanner = nil
        completedResult = nil
        isRunning = true
        progressValue = 0.04
        progressMessage = "Starter Video Desk…"

        let videoArg = videoInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let wishesArg = wishesText.trimmingCharacters(in: .whitespacesAndNewlines)
        let wishesFileArg = wishesFile.trimmingCharacters(in: .whitespacesAndNewlines)

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: RuntimePaths.pythonExecutable())
        var args = ["-I", RuntimePaths.cliScript(), "run-job", "--video", videoArg, "--language", "da"]
        if !wishesArg.isEmpty {
            args += ["--wishes", wishesArg]
        }
        if !wishesFileArg.isEmpty {
            args += ["--wishes-file", wishesFileArg]
        }
        proc.arguments = args
        proc.environment = RuntimePaths.cleanEnv()

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        self.activeProcess = proc

        Task.detached(priority: .userInitiated) {
            do {
                try proc.run()
                var buffer = Data()
                let handle = outPipe.fileHandleForReading

                while true {
                    let chunk = handle.availableData
                    if chunk.isEmpty { break }
                    buffer.append(chunk)
                    while let nl = buffer.firstIndex(of: UInt8(ascii: "\n")) {
                        let lineData = buffer.subdata(in: buffer.startIndex..<nl)
                        buffer.removeSubrange(buffer.startIndex...nl)
                        if let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any],
                           let event = obj["event"] as? String {
                            if event == "progress" {
                                let msg = (obj["message"] as? String) ?? "Arbejder…"
                                let prog = (obj["progress"] as? Double) ?? 0.2
                                await MainActor.run {
                                    self.progressMessage = msg
                                    self.progressValue = prog
                                }
                            } else if event == "complete", let resObj = obj["result"] {
                                if let resData = try? JSONSerialization.data(withJSONObject: resObj),
                                   let decoded = try? JSONDecoder().decode(JobResult.self, from: resData) {
                                    await MainActor.run {
                                        self.completedResult = decoded
                                        self.progressValue = 1.0
                                        self.progressMessage = "Dine klip er klar!"
                                        NSSound(named: NSSound.Name("Glass"))?.play()
                                        NSApp.requestUserAttention(.informationalRequest)
                                    }
                                }
                            } else if event == "error" {
                                let errMsg = (obj["error"] as? String) ?? "Ukendt fejl i Video Desk."
                                await MainActor.run {
                                    self.errorBanner = errMsg
                                }
                            }
                        }
                    }
                }

                proc.waitUntilExit()
                let stderrStr = String(data: errPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
                await MainActor.run {
                    self.activeProcess = nil
                    self.isRunning = false
                    if proc.terminationStatus != 0 && self.errorBanner == nil && self.completedResult == nil {
                        self.errorBanner = stderrStr.isEmpty ? "Klipning blev afbrudt." : stderrStr
                    }
                }
            } catch {
                await MainActor.run {
                    self.activeProcess = nil
                    self.isRunning = false
                    self.errorBanner = error.localizedDescription
                }
            }
        }
    }

    func cancelWorker() {
        activeProcess?.terminate()
        activeProcess = nil
        isRunning = false
        progressValue = 0
        progressMessage = ""
    }

    func openExportFolder() {
        guard let dir = completedResult?.export_dir else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: dir))
    }

    func resetForNextVideo() {
        completedResult = nil
        videoInput = ""
        wishesText = ""
        wishesFile = ""
        progressValue = 0
        progressMessage = ""
        errorBanner = nil
    }

    // MARK: - Subprocess helpers

    nonisolated private static func runRaw(_ exec: String, _ args: [String]) throws -> (Int32, String, String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: exec)
        proc.arguments = args
        proc.environment = RuntimePaths.cleanEnv()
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

    nonisolated private static func runCLI(_ subArgs: [String]) throws -> Data {
        let (code, out, err) = try runRaw(RuntimePaths.pythonExecutable(), ["-I", RuntimePaths.cliScript()] + subArgs)
        guard code == 0 else {
            let msg = err.trimmingCharacters(in: .whitespacesAndNewlines)
            throw NSError(domain: "VideoDesk", code: Int(code), userInfo: [NSLocalizedDescriptionKey: msg.isEmpty ? out : msg])
        }
        return Data(out.utf8)
    }

    nonisolated private static func fetchGDriveStatus() -> GDriveStatus {
        if let data = try? runCLI(["gdrive-status"]),
           let decoded = try? JSONDecoder().decode(GDriveStatus.self, from: data) {
            return decoded
        }
        return GDriveStatus(has_oauth_client: false, connected: false, email: nil, needs_relogin: false)
    }

    nonisolated private static func fetchClaudeStatus() -> ClaudeStatus {
        if let data = try? runCLI(["claude-status"]),
           let decoded = try? JSONDecoder().decode(ClaudeStatus.self, from: data) {
            return decoded
        }
        return ClaudeStatus(installed: false, authenticated: false, binary: nil, account: nil, note: nil)
    }
}

// MARK: - Views

struct MainOverlayView: View {
    @StateObject private var model = VideoDeskModel()
    @State private var isDropTargeted = false

    var body: some View {
        ZStack {
            VStack(alignment: .leading, spacing: 20) {
                headerBar
                Divider()

                if model.isRunning {
                    loadingOverlay
                } else {
                    mainTwoButtonBody
                }
            }
            .padding(24)
            .frame(width: 560, height: 460)
            .background(Color(nsColor: .windowBackgroundColor))
        }
        .onAppear {
            model.bootstrap()
        }
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            for provider in providers {
                _ = provider.loadObject(ofClass: URL.self) { url, _ in
                    if let url = url {
                        Task { @MainActor in model.handleFileDrop([url]) }
                    }
                }
            }
            return true
        }
        .sheet(item: Binding(
            get: { model.completedResult.map { ReadySheetItem(result: $0) } },
            set: { if $0 == nil { model.completedResult = nil } }
        )) { item in
            ReadyPopupView(
                result: item.result,
                onOpenFolder: { model.openExportFolder() },
                onNextVideo: { model.resetForNextVideo() }
            )
        }
    }

    private var headerBar: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Video Desk")
                    .font(.title3.weight(.semibold))
                Text("Dansk podcast- & videoklipning")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Spacer()

            // Google Drive connection pill
            if model.gdrive.connected {
                Menu {
                    Text(model.gdrive.email ?? "Google Drive forbundet")
                    Divider()
                    Button("Skift Google-konto…") { model.connectGoogleDrive() }
                    Button("Log ud af Google Drive") { model.disconnectGoogleDrive() }
                } label: {
                    statusPill(connected: true, title: model.gdrive.email ?? "Google Drive")
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
            } else {
                Button {
                    model.connectGoogleDrive()
                } label: {
                    statusPill(
                        connected: false,
                        title: model.connectingDrive
                            ? "Forbinder Drive…"
                            : (model.gdrive.has_oauth_client ? "Forbind Google Drive" : "Indlæs Drive OAuth…")
                    )
                }
                .buttonStyle(.plain)
                .disabled(model.connectingDrive)
            }

            // Claude connection pill
            if model.claude.authenticated {
                statusPill(connected: true, title: "Claude klar")
            } else {
                Button {
                    model.connectClaude()
                } label: {
                    statusPill(
                        connected: false,
                        title: model.connectingClaude ? (model.claudeConnectLabel.isEmpty ? "Forbinder…" : model.claudeConnectLabel) : "Forbind Claude"
                    )
                }
                .buttonStyle(.plain)
                .disabled(model.connectingClaude)
            }
        }
    }

    private func statusPill(connected: Bool, title: String) -> some View {
        HStack(spacing: 6) {
            Circle()
                .fill(connected ? Color.green : Color.secondary.opacity(0.5))
                .frame(width: 7, height: 7)
            Text(title)
                .font(.caption.weight(.medium))
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(Color.primary.opacity(connected ? 0.06 : 0.09), in: Capsule())
    }

    private var mainTwoButtonBody: some View {
        VStack(alignment: .leading, spacing: 16) {
            // Action 1: Video link or file upload
            VStack(alignment: .leading, spacing: 8) {
                Text("1. Video (Google Drive-link eller lokal fil)")
                    .font(.subheadline.weight(.medium))
                HStack(spacing: 8) {
                    TextField("Indsæt Google Drive-link (fx https://drive.google.com/file/d/…)", text: $model.videoInput)
                        .textFieldStyle(.roundedBorder)
                    Button("Vælg fil…") {
                        model.pickLocalVideo()
                    }
                }
            }
            .padding(12)
            .background(
                RoundedRectangle(cornerRadius: 10)
                    .strokeBorder(isDropTargeted ? Color.accentColor : Color.primary.opacity(0.12), lineWidth: isDropTargeted ? 2 : 1)
            )

            // Optional Danish wishes / earmarks
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Ønsker & øremærkninger (valgfrit — dansk)")
                        .font(.subheadline.weight(.medium))
                    Spacer()
                    Button(model.wishesFile.isEmpty ? "Vedhæft .md-fil…" : URL(fileURLWithPath: model.wishesFile).lastPathComponent) {
                        model.pickWishesFile()
                    }
                    .buttonStyle(.link)
                    .font(.caption)
                }

                TextEditor(text: $model.wishesText)
                    .font(.body)
                    .frame(height: 92)
                    .padding(6)
                    .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .strokeBorder(Color.primary.opacity(0.12), lineWidth: 1)
                    )
                    .overlay(alignment: .topLeading) {
                        if model.wishesText.isEmpty {
                            Text("Fx: Klip hvor vi taler om prissætning og håndværk. Udelad sponsorlæsningen i starten.")
                                .font(.callout)
                                .foregroundStyle(.tertiary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 10)
                                .allowsHitTesting(false)
                        }
                    }
            }

            if let err = model.errorBanner {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(.red)
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            Spacer(minLength: 0)

            // Action 2: Launch hidden Claude MCP worker
            HStack(alignment: .center) {
                if let reason = model.blockedReason {
                    Text(reason)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("Gemmes i Overførsler/Video Desk/YYYY-MM-DD/")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button {
                    model.startWorker()
                } label: {
                    Text("Start klipning")
                        .font(.body.weight(.medium))
                        .padding(.horizontal, 16)
                        .padding(.vertical, 4)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(!model.canLaunchWorker)
            }
        }
    }

    private var loadingOverlay: some View {
        VStack(spacing: 20) {
            Spacer()
            ProgressView(value: model.progressValue, total: 1.0)
                .progressViewStyle(.linear)
                .frame(maxWidth: 380)

            VStack(spacing: 6) {
                Text(model.progressMessage.isEmpty ? "Arbejder…" : model.progressMessage)
                    .font(.headline)
                    .multilineTextAlignment(.center)
                Text("Claude analyserer lyd, dansk tale og klipper videoerne i baggrunden.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }

            Spacer()

            Button("Annuller") {
                model.cancelWorker()
            }
            .buttonStyle(.bordered)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct ReadySheetItem: Identifiable {
    let result: JobResult
    var id: String { result.episode_id + result.export_dir }
}

struct ReadyPopupView: View {
    let result: JobResult
    let onOpenFolder: () -> Void
    let onNextVideo: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 32))
                    .foregroundStyle(.green)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Dine klip er klar!")
                        .font(.title2.weight(.semibold))
                    Text("\(result.clip_count) klip gemt i \(URL(fileURLWithPath: result.export_dir).lastPathComponent)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(result.clips) { clip in
                        HStack(spacing: 8) {
                            Image(systemName: clip.qa_passed ? "checkmark" : "exclamationmark.triangle")
                                .font(.caption.weight(.bold))
                                .foregroundStyle(clip.qa_passed ? .green : .orange)
                            Text(String(format: "%02d. %@", clip.index, clip.title))
                                .font(.callout)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
            }
            .frame(maxHeight: 160)

            HStack {
                Button("Klip en ny video") {
                    onNextVideo()
                }
                Spacer()
                Button("Åbn mappe i Finder") {
                    onOpenFolder()
                }
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
        .frame(width: 440, height: 320)
    }
}

@main
struct VideoDeskMacApp: App {
    var body: some Scene {
        WindowGroup {
            MainOverlayView()
        }
        .windowResizability(.contentSize)
    }
}
