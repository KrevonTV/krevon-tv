//
//  MasterReachability.swift
//  KrevonPlayer
//
//  Tiny background poller that keeps an Observable flag in sync with
//  whether master is reachable. Drives the ConnectionOverlay (so the
//  user sees a clear "master down" message instead of staring at a
//  black screen) and the diagnostics row in SettingsView.
//
//  Strategy: hit GET /system/health every 10s with a 5s timeout. Any
//  2xx counts as reachable. Network errors / non-2xx → unreachable.
//  Cheap on home LAN, doesn't touch master often enough to matter.
//
//  We poll continuously rather than reacting only to actual sync
//  failures because:
//   - The user can be staring at the screen without anything happening
//     (mid-show pause between schedule items) — we still want them
//     to know if master died in the background
//   - The signal needs to recover quickly when master comes back so the
//     overlay clears without waiting for the next sync interval
//

import Foundation
import Observation
import Network
import CryptoKit
#if canImport(UIKit)
import UIKit
#endif

extension Notification.Name {
    /// Fired when the reachability poller observes a transition from
    /// "unreachable (or never-probed)" → "reachable". Subscribers
    /// (notably `PlaybackController.recoverAfterMasterReconnect`)
    /// use it to re-sync state that may have drifted while master
    /// was unreachable — e.g. the mpv prefetched playlist burning
    /// through positions on each connection-refused fetch and landing
    /// on the wrong show when master returns (the bug seen
    /// on 2026-05-05). See backlog/mac_player_master_reconnect_drift.md.
    static let krevonMasterDidReconnect = Notification.Name("KrevonMasterDidReconnect")

    /// Fired when the app starts using another of its server's addresses
    /// (`ServerAddresses.move`: home ↔ away). The server never looked
    /// unreachable when the network change itself prompted the move, so
    /// `krevonMasterDidReconnect` does not fire; but what a live channel
    /// has lined up to play is addressed to the address just left, and
    /// has to be asked for again where the server answers now
    /// (`PlaybackController.recoverAfterServerMoved`).
    static let krevonServerAddressMoved = Notification.Name("KrevonServerAddressMoved")
}

@Observable
final class MasterReachability {
    static let shared = MasterReachability()

    /// True if the most recent /system/health probe got a 2xx. nil
    /// before the first probe completes (so the overlay doesn't flash
    /// "Master down!" during the first second after launch).
    private(set) var isReachable: Bool? = nil

    /// Timestamp of the most recent probe (success or failure). The
    /// settings/diagnostics view uses this for the "checked Ns ago"
    /// label.
    private(set) var lastChecked: Date? = nil

    /// Last network/HTTP error message. Useful in the diagnostics view
    /// so the user can tell apart "wrong URL" from "master process
    /// crashed" from "network unplugged".
    private(set) var lastError: String? = nil

    private var pollTask: Task<Void, Never>?

    /// /system/ping answers from the server's event loop and touches
    /// nothing; /system/health measures disk, logs and backups first and
    /// was slow to answer while the server filed a new show (2026-12-05).
    /// A server older than that answers ping with 404: health then.
    private var probePath = "/system/ping"

    private init() {}

    /// Kick the recurring poll. Called from AppDelegate after the server
    /// starts. Idempotent — repeated calls re-arm the loop without
    /// piling up tasks.
    func start() {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            // Initial probe immediately so first overlay decision lands
            // within seconds of launch, then poll on interval.
            await self?.probe()
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 10_000_000_000)  // 10s
                if Task.isCancelled { return }
                await self?.probe()
            }
        }
    }

    func stop() {
        pollTask?.cancel()
        pollTask = nil
    }

    /// One-shot probe used by the "Sync Now" button to refresh status
    /// immediately after a manual sync.
    func probeNow() async {
        await probe()
    }

    @MainActor
    private func probe() async {
        let masterURL = SettingsStore.shared.current.masterURL
        guard let base = masterURL,
              !base.isEmpty,
              let url = URL(string: "\(base)\(probePath)") else {
            isReachable = false
            lastChecked = Date()
            lastError = "no server URL configured"
            return
        }

        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 5

        // Snapshot the previous state before probing so we can detect
        // the unreachable→reachable transition. nil (never probed) is not
        // "unreachable": the first successful probe after launch must
        // NOT fire a recovery — playback hasn't started and tune events
        // load for themselves. Counting nil as unreachable did fire one
        // (release review 2026-12-04).
        let wasReachable = isReachable

        do {
            let (_, resp) = try await URLSession.shared.masterData(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 404 && probePath != "/system/health" {
                probePath = "/system/health"
                NSLog("[MasterReachability] server has no /system/ping; checking /system/health")
                await probe()
                return
            }
            if (200..<300).contains(code) {
                isReachable = true
                lastError = nil
            } else {
                isReachable = false
                lastError = "server returned HTTP \(code)"
            }
        } catch {
            isReachable = false
            lastError = error.localizedDescription
        }
        lastChecked = Date()
        // Not answering where it was: maybe it answers at another of its
        // addresses (home ↔ away; ServerAddresses).
        if isReachable == false {
            ServerAddresses.shared.unreachable()
        }

        // Post the reconnect notification on the false→true edge AFTER
        // the visible state has been updated. Posted on the main
        // queue (this method is @MainActor) so observers run there.
        if isReachable == true && wasReachable == false {
            NSLog("[MasterReachability] reconnect detected — posting "
                  + "krevonMasterDidReconnect (recovery for "
                  + "PlaybackController's prefetched-playlist drift bug)")
            NotificationCenter.default.post(
                name: .krevonMasterDidReconnect, object: nil,
            )
        }
    }
}

// MARK: - Quiet outages for the server pollers

/// Keeps a poller's log to two lines per outage: one when its requests
/// to the server start failing, one when they work again. Before
/// 2026-11-28 MusicVideoStrapMonitor wrote the same "poll failed: Could
/// not connect to the server." line every 1.5 s for as long as the
/// server was away — dozens of identical lines for a 30 s restart —
/// and the weather and watch-progress loops repeated theirs on every
/// tick too.
///
/// `pause` is the poller's sleep between polls: the normal interval
/// while things work, a stretched one while they don't, cut short the
/// moment MasterReachability sees the server come back.
final class MasterOutageLog: @unchecked Sendable {
    private let tag: String
    private let what: String
    private let lock = NSLock()
    private var failures = 0
    private var failingSince: Date?

    /// `tag` is the log prefix ("MusicVideoStrapMonitor"); `what` names
    /// the thing that recovers ("poll", "progress recording").
    init(_ tag: String, what: String = "poll") {
        self.tag = tag
        self.what = what
    }

    /// A request failed. Logs `message` for the first failure of an
    /// outage only.
    func failed(_ message: String) {
        lock.lock()
        failures += 1
        let first = failures == 1
        if first { failingSince = Date() }
        lock.unlock()
        if first {
            NSLog("%@", "[\(tag)] \(message) — not repeating this until the \(what) works again")
        }
    }

    /// A request worked. Logs once if it ends an outage.
    func succeeded() {
        lock.lock()
        let n = failures
        let since = failingSince
        failures = 0
        failingSince = nil
        lock.unlock()
        guard n > 0 else { return }
        let secs = Int(Date().timeIntervalSince(since ?? Date()))
        NSLog("%@", "[\(tag)] \(what) works again after \(secs)s (\(n) failed)")
    }

    private var failureCount: Int {
        lock.lock(); defer { lock.unlock() }
        return failures
    }

    /// Sleep until the next poll is due: `normal` seconds while the
    /// last poll worked; while polls are failing, twice as long per
    /// failure in a row, up to `cap`. A failing poller is let go early
    /// when MasterReachability (which keeps probing every 10 s) sees
    /// the server go from unreachable to reachable, so recovery is not
    /// held back by the stretched wait.
    @MainActor
    func pause(normal: TimeInterval, cap: TimeInterval) async {
        let n = failureCount
        guard n > 0 else {
            try? await Task.sleep(nanoseconds: UInt64(normal * 1_000_000_000))
            return
        }
        let total = min(cap, normal * pow(2, Double(min(n, 16))))
        var waited: TimeInterval = 0
        var sawDown = MasterReachability.shared.isReachable != true
        while waited < total, !Task.isCancelled {
            let step = min(2.0, normal, total - waited)
            try? await Task.sleep(nanoseconds: UInt64(step * 1_000_000_000))
            waited += step
            if MasterReachability.shared.isReachable == true {
                if sawDown { return }
            } else {
                sawDown = true
            }
        }
    }
}

// MARK: - The server's addresses (home, Tailscale, public)

/// Which server this device is paired with, and every address it answers
/// at (the server's krevon/server_identity.py, 2026-12-09). A phone used to
/// know its server only by the one address it was given: at home that
/// address went over the internet, and away a home address didn't answer
/// at all. Now the device learns the server's ID and its addresses, and
/// when the network changes (Wi-Fi to cellular, another Wi-Fi) or the
/// server stops answering, it tries them in order — home (a second's
/// wait), Tailscale, the public names — and moves to the first that
/// proves it is this server. The proof is a challenge only the server
/// holding this device's pairing can answer, and only for its own
/// address, so nothing private goes to a stranger's box at the same
/// address on someone else's network. Moving changes no screen: the
/// address, the pairing and the media key's binding follow it.
@MainActor
@Observable
final class ServerAddresses {
    static let shared = ServerAddresses()

    private(set) var serverID: String?
    /// Base URLs, best first for a device at home.
    private(set) var addresses: [String] = []
    /// Where it was found last: "home", "tailscale" or "public".
    private(set) var kinds: [String: String] = [:]

    @ObservationIgnored private var monitor: NWPathMonitor?
    @ObservationIgnored private var busy = false
    @ObservationIgnored private var lastTry = Date.distantPast
    @ObservationIgnored private var settle: Task<Void, Never>?
    @ObservationIgnored private let store = UserDefaults.standard
    /// Looks on the home network for the server with this ID and gives its
    /// addresses (set by the TV/phone app, which can browse Bonjour): when
    /// none of the known addresses answers (its home address changed — a
    /// new router, a reset), the server is found again by its ID.
    @ObservationIgnored var discover: ((String) async -> [String])?

    private init() {
        serverID = store.string(forKey: "krevon.server.id")
        addresses = store.stringArray(forKey: "krevon.server.addresses") ?? []
        kinds = (store.dictionary(forKey: "krevon.server.kinds") as? [String: String]) ?? [:]
    }

    private func save() {
        store.set(serverID, forKey: "krevon.server.id")
        store.set(addresses, forKey: "krevon.server.addresses")
        store.set(kinds, forKey: "krevon.server.kinds")
    }

    /// Watch the network and learn the server's addresses. Idempotent.
    func start() {
        guard monitor == nil else { return }
        // Away from home (AwayNet): what the server offers, and the door.
        AwayNet.shared.start()
        #if !os(macOS)
        // Back at the front: the system closed what the app listened on
        // while it was away (the door), and the network may be another.
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification,
                                               object: nil, queue: .main) { _ in
            Task { @MainActor in
                await AwayNet.shared.appBecameActive()
                await ServerAddresses.shared.reconsider()
            }
        }
        #endif
        let m = NWPathMonitor()
        m.pathUpdateHandler = { _ in
            Task { @MainActor in ServerAddresses.shared.networkChanged() }
        }
        m.start(queue: DispatchQueue.global(qos: .utility))
        monitor = m
        Task {
            // The addresses known from last time first: opened away from
            // home, asking the saved home address who it is waited out a
            // whole timeout before any other was tried (2026-12-10). Then
            // learn where else it answers, at the address now in use.
            await reconsider()      // at home with the public address: home from the start
            await learn()
            await reconsider()
        }
    }

    /// Kind of the address in use ("home", "public" …), for Settings.
    var currentKind: String? {
        let current = MasterPairing.normalize(SettingsStore.shared.current.masterURL)
        // The door (AwayNet) is always "away", also before the server has
        // been asked where else it answers (a device let in by an invite):
        // Settings then says so instead of showing the door's own address,
        // which reads as if the server were on this device.
        if current == MasterPairing.normalize(AwayNet.doorURL) { return "away" }
        return kinds[current]
    }

    /// Is `a` one of this server's addresses, as is `b`? (Same server.)
    func sameServer(_ a: String?, _ b: String?) -> Bool {
        let known = Set(addresses.map(MasterPairing.normalize))
        return known.contains(MasterPairing.normalize(a)) && known.contains(MasterPairing.normalize(b))
    }

    /// A URL made at another address of this server, at the one in use
    /// now (a download started at home, carried on away).
    func rebase(_ url: URL) -> URL {
        guard let current = SettingsStore.shared.current.masterURL,
              let base = addresses.first(where: { url.absoluteString.lowercased().hasPrefix(MasterPairing.normalize($0) + "/") }),
              MasterPairing.normalize(base) != MasterPairing.normalize(current),
              sameServer(base, current) else { return url }
        let rest = String(url.absoluteString.dropFirst(MasterPairing.normalize(base).count))
        return URL(string: MasterPairing.normalize(current) + rest) ?? url
    }

    private func networkChanged() {
        settle?.cancel()
        settle = Task {
            try? await Task.sleep(for: .seconds(2))          // the new network settles
            guard !Task.isCancelled else { return }
            await reconsider()
        }
    }

    /// The server stopped answering at the address in use (at most every
    /// 20 seconds).
    func unreachable() {
        guard Date().timeIntervalSince(lastTry) > 20 else { return }
        Task { await reconsider() }
    }

    /// Ask the server in use which it is and where else it answers.
    func learn() async {
        guard let base = SettingsStore.shared.current.masterURL, !base.isEmpty,
              let ping = URL(string: base + "/system/ping"),
              let list = URL(string: base + "/system/addresses") else { return }
        var pingReq = URLRequest(url: ping)
        pingReq.timeoutInterval = 5     // not the session's 60 s: away, it just doesn't answer
        guard let (data, _) = try? await URLSession.shared.data(for: pingReq),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = json["id"] as? String, !id.isEmpty else { return }   // an older server: nothing to learn
        var known = (id == serverID) ? addresses : []
        var kinds = (id == serverID) ? self.kinds : [:]
        if let (data, resp) = try? await URLSession.shared.masterData(from: list),
           (resp as? HTTPURLResponse)?.statusCode == 200,
           let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           body["id"] as? String == id,
           let rows = body["addresses"] as? [[String: Any]] {
            known = []
            for r in rows {
                guard let url = r["url"] as? String, !url.isEmpty else { continue }
                known.append(url)
                kinds[MasterPairing.normalize(url)] = r["kind"] as? String
            }
        }
        // The address in use is one of them, whatever the server listed.
        if !known.map(MasterPairing.normalize).contains(MasterPairing.normalize(base)) {
            known.append(base)
        }
        // And the door to it on this device (AwayNet), once there is one.
        if AwayNet.shared.hasPlace, !known.map(MasterPairing.normalize).contains(MasterPairing.normalize(AwayNet.doorURL)) {
            known.append(AwayNet.doorURL)
        }
        if AwayNet.shared.hasPlace { kinds[MasterPairing.normalize(AwayNet.doorURL)] = "away" }
        serverID = id
        addresses = known
        self.kinds = kinds
        save()
    }

    /// Use the best address that answers and proves itself: home first,
    /// then the door on this device to the server on its owner's own
    /// network (AwayNet, when this device is set up for it), then the
    /// server's other addresses.
    func reconsider() async {
        guard !busy, let id = serverID, let pairing = MasterPairing.stored(),
              !pairing.token.isEmpty, !pairing.player_id.isEmpty,
              addresses.count > 1 || AwayNet.shared.usable else { return }
        busy = true
        defer { busy = false }
        lastTry = Date()
        let current = SettingsStore.shared.current.masterURL
        let door = MasterPairing.normalize(AwayNet.doorURL)
        let home = addresses.filter { kinds[MasterPairing.normalize($0)] == "home" }
        let others = addresses.filter { kinds[MasterPairing.normalize($0)] != "home" && MasterPairing.normalize($0) != door }
        // The server is this same computer: nothing is nearer, and it
        // answers there with the network down. A Mac that is server and TV
        // would be moved to its own address on the home network, which goes
        // when the Wi-Fi does (2026-12-28).
        if let current, Self.onThisComputer(current),
           await verify(current, id: id, pairing: pairing) {
            AwayNet.shared.rest()
            return
        }
        for base in home where await verify(base, id: id, pairing: pairing) {
            if MasterPairing.normalize(base) != MasterPairing.normalize(current) {
                move(to: base, pairing: pairing)
            }
            AwayNet.shared.rest()       // at home the door isn't needed
            return
        }
        if AwayNet.shared.usable, let open = await AwayNet.shared.open(),
           await verify(open, id: id, pairing: pairing) {
            if !addresses.map(MasterPairing.normalize).contains(door) { addresses.append(open) }
            kinds[door] = "away"
            save()
            if MasterPairing.normalize(current) != door { move(to: open, pairing: pairing) }
            return
        }
        for base in others where await verify(base, id: id, pairing: pairing) {
            if MasterPairing.normalize(base) != MasterPairing.normalize(current) {
                move(to: base, pairing: pairing)
            }
            return
        }
        // None answered: is it on this network under another address?
        guard let discover else { return }
        let known = Set(addresses.map(MasterPairing.normalize))
        for base in await discover(id) where !known.contains(MasterPairing.normalize(base)) {
            if await verify(base, id: id, pairing: pairing) {
                addresses.insert(base, at: 0)       // at home: first from now on
                kinds[MasterPairing.normalize(base)] = "home"
                save()
                move(to: base, pairing: pairing)
                return
            }
        }
    }

    /// Away from home was turned off on this device: the door is no
    /// longer one of the server's addresses, and if it was the one in use
    /// another is found.
    func doorClosedForGood() async {
        let door = MasterPairing.normalize(AwayNet.doorURL)
        addresses.removeAll { MasterPairing.normalize($0) == door }
        kinds[door] = nil
        save()
        guard MasterPairing.normalize(SettingsStore.shared.current.masterURL) == door,
              let id = serverID, let pairing = MasterPairing.stored() else { return }
        for base in addresses where await verify(base, id: id, pairing: pairing) {
            move(to: base, pairing: pairing)
            return
        }
    }

    /// Is the server at `base` running on the same computer as this app
    /// (localhost)? The door to a server far away (AwayNet) is a localhost
    /// address too, and isn't one of these.
    nonisolated static func onThisComputer(_ base: String) -> Bool {
        guard let url = URL(string: base), let host = url.host?.lowercased() else { return false }
        guard host == "localhost" || host == "::1" || host == "[::1]" || host.hasPrefix("127.") else { return false }
        return url.port != Int(AwayNet.doorPort)
    }

    /// The Host the device sends for `url` ("name" or "name:port").
    nonisolated static func hostField(_ url: URL) -> String {
        let host = (url.host ?? "").lowercased()
        return url.port.map { "\(host):\($0)" } ?? host
    }

    /// The answer the server that holds `token` gives at `host` for `nonce`.
    nonisolated static func expectedProof(token: String, server: String, host: String, nonce: String) -> String {
        let key = SHA256.hash(data: Data(token.utf8)).map { String(format: "%02x", $0) }.joined()
        let mac = HMAC<SHA256>.authenticationCode(for: Data("\(server)\n\(host)\n\(nonce)".utf8),
                                                   using: SymmetricKey(data: Data(key.utf8)))
        return mac.map { String(format: "%02x", $0) }.joined()
    }

    /// Does the server at `base` answer as this one, with the proof?
    private func verify(_ base: String, id: String, pairing: MasterPairing.Stored) async -> Bool {
        let nonce = UUID().uuidString
        guard var comps = URLComponents(string: base + "/system/ping") else { return false }
        comps.queryItems = [URLQueryItem(name: "nonce", value: nonce),
                            URLQueryItem(name: "player", value: pairing.player_id)]
        guard let url = comps.url, let hostURL = URL(string: base) else { return false }
        var req = URLRequest(url: url)
        // The home address is tried first: away, it just doesn't answer.
        req.timeoutInterval = kinds[MasterPairing.normalize(base)] == "home" ? 1.5 : 5
        // Nothing private goes with it: no token until this answers.
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              json["id"] as? String == id,
              let proof = json["proof"] as? String else { return false }
        return proof == Self.expectedProof(token: pairing.token, server: id,
                                           host: Self.hostField(hostURL), nonce: nonce)
    }

    /// Use `base` from now on: the same server, so the pairing and the
    /// media key move with it, and no screen changes.
    private func move(to base: String, pairing: MasterPairing.Stored) {
        let old = SettingsStore.shared.current.masterURL
        // The address it leaves is this server's too (the device was
        // paired there): known, so nothing mid-move takes the two for
        // different servers.
        if let old, !old.isEmpty, !addresses.map(MasterPairing.normalize).contains(MasterPairing.normalize(old)) {
            addresses.append(old)
            save()
        }
        do {
            try MasterPairing.store(token: pairing.token, masterURL: base,
                                    playerID: pairing.player_id, name: pairing.name)
            try SettingsStore.shared.update { s in
                if self.sameServer(s.cachedMediaSecretBoundMasterURL, base) {
                    s.cachedMediaSecretBoundMasterURL = base
                }
                s.masterURL = base
            }
        } catch {
            NSLog("%@", "[ServerAddresses] could not move to \(base): \(error.localizedDescription)")
            return
        }
        UserDefaults.standard.set(base, forKey: "serverURL")
        NSLog("%@", "[ServerAddresses] the server answers at \(base) now (\(kinds[MasterPairing.normalize(base)] ?? "?"); was \(old ?? "-"))")
        // A channel that is playing has its next files lined up at the
        // address just left: it asks for them again here.
        NotificationCenter.default.post(name: .krevonServerAddressMoved, object: nil)
        // The pairing is checked here at once. Its check at the address
        // just left had failed and it was waiting a minute to try again:
        // an app opened somewhere other than where it was last used (home
        // then away, or the server's address changed) found the server in
        // a few seconds and then sat on "Updating" for the rest of that
        // minute (2026-12-16: 60 s in four starts out of four).
        PairingAgent.shared.wake()
        Task { await MasterReachability.shared.probeNow() }
    }
}
