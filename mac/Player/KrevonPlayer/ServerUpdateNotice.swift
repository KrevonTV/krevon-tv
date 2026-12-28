//
//  ServerUpdateNotice.swift
//  KrevonPlayer
//
//  "Your Krevon server has an update" (2026-11-30). Servers never update
//  themselves: their owner runs ./krevon-server update, and the players
//  follow that night. So that the owner hears about a new version, every
//  TV shows this notice when its Guide or Settings opens (never over a
//  show) and keeps showing it there until someone dismisses it with OK or
//  Back. Dismissed once, it stays away for that version; the next version
//  brings it back. Settings → Software Update → Server update notices
//  turns it off on this Mac.
//
//  What the server knows comes from GET /system/server-update (the
//  server's krevon/server_update_check.py), asked once an hour with this
//  TV's pairing token. The Linux and Windows players do the same
//  (krevon/qt/server_notice.py).
//
//  The same card asks one question, once (2026-12-12, Away from home,
//  AwayNet.swift): a device whose server can keep it connected away from
//  home, and whose owner has not said yes or no on it yet, asks "Use this
//  TV away from home?" when its Guide or Settings opens. OK is yes, Back
//  is not now; either way it is not asked again, and the switch stays in
//  Settings, under This Player. A server update that is due is shown
//  first. On the Mac it is this card; the Apple TV shows it as the
//  system's own question (AwayAsk, in the TV app).
//

import Foundation
import SwiftUI

@MainActor
@Observable
final class ServerUpdateNotice {
    static let shared = ServerUpdateNotice()

    enum Place { case guide, settings }

    /// The newer Krevon the server can install, or nil.
    private(set) var availableVersion: String?
    private(set) var command: String = "./krevon-server update"
    /// The server's own sentence on how its owner updates it (it knows
    /// whether it is the Docker install or the Mac or Windows app). Empty
    /// from a server older than that: the card then builds one from
    /// `command`.
    private(set) var how: String = ""
    /// On screen right now. While true the card owns OK and Back, and
    /// no other key reaches what is under it.
    private(set) var visible = false
    /// What the card is showing.
    enum Kind { case update, away }
    private(set) var kind: Kind = .update
    private var place: Place?
    private var pollTask: Task<Void, Never>?

    private static let dismissedKey = "serverUpdateNoticeDismissedVersion"

    private init() {}

    var dismissedVersion: String? {
        UserDefaults.standard.string(forKey: Self.dismissedKey)
    }

    /// A version this Mac has not dismissed, and notices are on.
    var pending: Bool {
        guard let v = availableVersion else { return false }
        return v != dismissedVersion && SettingsStore.shared.current.serverUpdateNotices
    }

    // MARK: - On screen

    /// The Guide or Settings opened: put the card up if it is due. A
    /// server update first; else the question about away from home.
    func show(_ where: Place) {
        if pending {
            kind = .update
        } else if AwayNet.shared.askDue {
            kind = .away
        } else {
            return
        }
        place = `where`
        visible = true
    }

    /// The Guide or Settings closed: take the card down, not dismissed.
    func hide(_ where: Place? = nil) {
        guard visible, `where` == nil || `where` == place else { return }
        visible = false
        place = nil
    }

    /// OK (yes) or Back (no) on the card. The update notice goes away
    /// for this version either way; the question about away from home is
    /// answered, and not asked again.
    func answer(yes: Bool) {
        guard kind == .away else { dismiss(); return }
        AwayNet.shared.set(wanted: yes)
        visible = false
        place = nil
    }

    /// OK or Back on the card: gone for this version.
    func dismiss() {
        if let v = availableVersion {
            UserDefaults.standard.set(v, forKey: Self.dismissedKey)
        }
        visible = false
        place = nil
    }

    // MARK: - Asking the server

    func start() {
        guard pollTask == nil else { return }
        pollTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(30))
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(for: .seconds(3600))
            }
        }
    }

    private struct Answer: Decodable {
        struct Status: Decodable {
            struct Available: Decodable { let version: String }
            let available: Available?
            let command: String?
            let how: String?
        }
        let serverUpdate: Status
        enum CodingKeys: String, CodingKey { case serverUpdate = "server_update" }
    }

    /// Ask the server once. A failure keeps what we had; the next hour
    /// tries again.
    func refresh() async {
        let base = (SettingsStore.shared.current.masterURL ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !base.isEmpty,
              let url = URL(string: (base.hasSuffix("/") ? String(base.dropLast()) : base)
                                    + "/system/server-update") else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 15
        do {
            let (data, response) = try await URLSession.shared.masterData(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { return }
            let answer = try JSONDecoder().decode(Answer.self, from: data)
            availableVersion = answer.serverUpdate.available?.version
            if let c = answer.serverUpdate.command, !c.isEmpty { command = c }
            if let h = answer.serverUpdate.how, !h.isEmpty { how = h }
            if availableVersion == nil { hide() }
        } catch {
            // Server unreachable or an older server without the route:
            // nothing to say.
        }
    }
}

/// The card. Display-only (no hit-testing): the remote drives it through
/// the key monitor in AppDelegate and RemoteKeyHandler.pressWebKey.
struct ServerUpdateNoticeOverlay: View {
    @State private var notice = ServerUpdateNotice.shared

    private var howText: String {
        notice.how.isEmpty
            ? "Whoever looks after the server can install it with \(notice.command) in its Krevon folder."
            : notice.how
    }

    private var title: String {
        notice.kind == .away ? AwayNet.questionTitle : "Your Krevon server has an update"
    }

    private var text: String {
        notice.kind == .away
            ? AwayNet.questionText
            : "Krevon \(notice.availableVersion ?? "") is available for the server this TV plays from. "
              + "\(howText) This TV updates itself after that."
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(title)
                .font(.system(size: 24, weight: .bold, design: .monospaced))
                .foregroundStyle(.white)
            Text(text)
                .font(.system(size: 17, design: .monospaced))
                .foregroundStyle(.white.opacity(0.85))
                .fixedSize(horizontal: false, vertical: true)
            Text(notice.kind == .away ? "OK: yes, turn it on  ·  Back: not now" : "OK or Back to dismiss")
                .font(.system(size: 14, design: .monospaced))
                .foregroundStyle(Color(red: 0.29, green: 0.56, blue: 0.89))
        }
        .padding(36)
        .frame(maxWidth: 640, alignment: .leading)
        .background(.black.opacity(0.88), in: RoundedRectangle(cornerRadius: 18))
        .overlay(RoundedRectangle(cornerRadius: 18)
            .strokeBorder(Color(red: 0.29, green: 0.56, blue: 0.89), lineWidth: 2))
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .allowsHitTesting(false)
        .transition(.opacity)
    }
}
