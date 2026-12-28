//
//  PairingAgent.swift
//  KrevonPlayer
//
//  Keeps this TV paired with its Krevon server (2026-11-28). Mac
//  counterpart of the Linux player's `PairingAgent`
//  (krevon/master_pairing.py); the handshake is described in the
//  server's krevon/player_pairing.py:
//
//    token stored  → GET /system/pairing/whoami every 10 min
//                      200  still paired
//                      401  the server revoked it → forget it, pair again
//                      404  a server without pairing → nothing to do
//                      unreachable → keep the token, try again later
//    no token      → GET /system/pairing/status
//                      404  an older server → leave everything as it was
//                      200  {supported, required}
//                    POST /system/pairing/request {name, platform:"mac"}
//                      → {request_id, poll_secret, code, expires_in}
//                    POST /system/pairing/poll every 5 s
//                      pending | approved (+ token, ONCE) | denied | expired
//
//  While it waits it publishes where things stand; ContentView shows
//  the "Pair this TV" card from that — only when the server REQUIRES
//  pairing. When it doesn't, the TV pairs silently in the background.
//
//  An unpaired TV waits quietly: the sync and the media-key fetch
//  report a "not paired yet" refusal here (`serverRefused`) instead of
//  logging an error every hour, and that also wakes the agent so a
//  revoked token is noticed at once rather than at the next re-check.
//

import Foundation
import Observation
import CryptoKit
#if os(macOS)
import IOKit
#else
import Security
#endif

@MainActor
@Observable
final class PairingAgent {
    static let shared = PairingAgent()

    enum Status: Equatable {
        case unknown        // not started / no server configured
        case paired
        case waiting        // asked; an admin has to approve
        case denied         // declined on the server; will ask again
        case unsupported    // the server has no pairing (older server)
        case unreachable
        case signIn         // a phone: its person signs in (profiles, 2026-12-10)
    }

    /// Who a phone is signed in as (profiles, 2026-12-10,
    /// docs/profiles-scope.md): its TV Shows, Movies and Music are theirs.
    /// The server knows it from the pairing token; this is for showing.
    struct Person: Codable, Equatable {
        let id: String
        let name: String
        let colour: String
        /// The server says this person is an admin: the phone's Settings
        /// offer what an admin does standing next to a device (invites,
        /// TVs waiting to be let in; PhoneAdmin). nil from a server that
        /// doesn't say, and for a person kept before it did.
        var admin: Bool? = nil
        /// Where the server keeps their photo ("" or nil for none).
        var photo: String? = nil
    }
    private(set) var person: Person? = PairingAgent.storedPerson()
    @ObservationIgnored private static let personKey = "krevon.person"

    private static func storedPerson() -> Person? {
        guard let d = UserDefaults.standard.data(forKey: personKey) else { return nil }
        return try? JSONDecoder().decode(Person.self, from: d)
    }

    private func remember(_ p: Person?) {
        guard p != person else { return }
        person = p
        if let p, let d = try? JSONEncoder().encode(p) {
            UserDefaults.standard.set(d, forKey: Self.personKey)
        } else {
            UserDefaults.standard.removeObject(forKey: Self.personKey)
        }
    }

    private static func person(from json: [String: Any]?) -> Person? {
        guard let u = json?["user"] as? [String: Any], let id = u["id"] as? String, !id.isEmpty else { return nil }
        return Person(id: id, name: (u["name"] as? String) ?? "", colour: (u["colour"] as? String) ?? "",
                      admin: u["admin"] as? Bool, photo: u["photo"] as? String)
    }

    /// Does this device pair by signing in? A phone, with a server that
    /// takes sign-ins.
    private static func signsIn(_ json: [String: Any]?) -> Bool {
        #if os(iOS)
        return (json?["sign_in"] as? Bool) == true
        #else
        return false
        #endif
    }

    /// The phone's person signs in: the username and password pair it (no
    /// code, no admin). nil when signed in, else what to tell them.
    func signIn(username: String, password: String) async -> String? {
        guard let master = configuredMaster() else { return "Choose a server first." }
        let name = Self.displayName()
        guard let r = await call(master, "/system/pairing/sign-in",
                                 body: ["username": username, "password": password, "name": name,
                                        "platform": Self.platform, "device": Self.deviceID]) else {
            return "The server didn't answer. Check the connection and try again."
        }
        switch r.status {
        case 200:
            guard let token = r.json?["token"] as? String, !token.isEmpty else {
                return "The server didn't answer as expected."
            }
            do {
                try MasterPairing.store(token: token, masterURL: master,
                                        playerID: (r.json?["player_id"] as? String) ?? "", name: name)
            } catch {
                return "This phone couldn't keep the sign-in (\(error.localizedDescription))."
            }
            remember(Self.person(from: r.json))
            publish(.paired)
            loggedWaiting = false
            NSLog("%@", "[Pairing] signed in as \(person?.name ?? "?")")
            NotificationCenter.default.post(name: .krevonPersonChanged, object: nil)
            if let onPaired { Task { await onPaired() } }
            wake()
            return nil
        case 401:
            return "That username and password don't match."
        case 429:
            return "Too many tries. Wait a few minutes and try again."
        default:
            return "The server couldn't sign you in (\(r.status))."
        }
    }

    /// An invite made for a person let this phone in (AwayNet.use(invite:)):
    /// it is theirs, as after a sign-in.
    func invited(as who: Person) {
        remember(who)
        NotificationCenter.default.post(name: .krevonPersonChanged, object: nil)
        wake()
    }

    /// Sign this phone out: it forgets its pairing and asks for a sign-in.
    func signOut() {
        MasterPairing.clear()
        remember(nil)
        NotificationCenter.default.post(name: .krevonPersonChanged, object: nil)
        publish(.signIn)
        wake()
    }

    private(set) var status: Status = .unknown
    /// The name this TV asked to be paired as (shown on the card and
    /// on the server's Clients page).
    private(set) var name: String = ""
    /// The 4-digit code the admin checks against the Clients page.
    private(set) var code: String = ""
    /// Did the server say unpaired TVs are refused? Only then is the
    /// card shown — a household that hasn't switched enforcement on
    /// yet pairs its TVs without anything appearing on screen.
    private(set) var required: Bool = false

    /// True while the on-TV card should be up.
    var cardVisible: Bool {
        required && (status == .waiting || status == .denied)
    }

    /// Runs once this TV has just been paired: re-fetch the media key
    /// and sync, which were refused until now. Set by AppDelegate.
    @ObservationIgnored var onPaired: (@Sendable () async -> Void)?

    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var sleepTask: Task<Void, Never>?
    @ObservationIgnored private var wakePending = false
    @ObservationIgnored private var loggedWaiting = false

    private static let pollSeconds: TimeInterval = 5
    private static let recheckSeconds: TimeInterval = 600      // paired: is the token still good?
    private static let retrySeconds: TimeInterval = 60         // server unreachable
    private static let deniedRetrySeconds: TimeInterval = 300

    /// Own session: short timeouts, no cookies or cache. Requests go
    /// through `masterData(for:)` like every other call to the server,
    /// so whoami carries the token.
    @ObservationIgnored private let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 10
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()

    private init() {}

    // MARK: - Lifecycle

    /// Start the agent. Idempotent. Safe before a server URL is set —
    /// it idles until there is one.
    func start() {
        guard task == nil else { return }
        task = Task { [weak self] in
            while let self, !Task.isCancelled {
                let delay = await self.step()
                await self.sleep(delay)
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
        sleepTask?.cancel()
    }

    /// Cut the current wait short (the server URL changed, or the
    /// server just refused us).
    func wake() {
        if let s = sleepTask {
            s.cancel()
        } else {
            wakePending = true
        }
    }

    /// The server answered a sync / media-key request with 401
    /// `pairing_required`. Expected while unpaired: say so ONCE, then
    /// stay quiet until this TV is paired.
    func serverRefused(_ what: String) {
        if !loggedWaiting {
            loggedWaiting = true
            NSLog("%@", "[Pairing] this TV is not paired with the Krevon server yet — \(what) waits until it is approved on the server's Clients page")
        }
        // Already asking → nothing to hurry. Otherwise (we thought we
        // were paired, or that the server had no pairing) look now.
        if status != .waiting && status != .denied {
            wake()
        }
    }

    /// Thread-agnostic entry to `serverRefused` for the sync paths.
    nonisolated static func noteServerRefused(_ what: String) {
        Task { @MainActor in PairingAgent.shared.serverRefused(what) }
    }

    /// What the server lists this TV as.
    nonisolated static var platform: String {
        #if os(macOS)
        "mac"
        #elseif os(tvOS)
        "tvos"
        #elseif os(visionOS)
        // (A server from before it knew the name lists it by this word.)
        "visionos"
        #else
        "ios"
        #endif
    }

    /// This device's fixed ID, sent when asking to pair: the server keeps
    /// one entry per device, so a reinstall replaces its old entry
    /// instead of adding one (a server had 25 for about 10 devices). On
    /// iPhone, iPad and Apple TV a random ID kept in the Keychain (it
    /// stays when the app is deleted; this device only, not synced or
    /// restored to another); on the Mac the hardware UUID. Scrambled
    /// before it is sent. "" when there is none.
    nonisolated static var deviceID: String {
        #if os(macOS)
        let service = IOServiceGetMatchingService(kIOMainPortDefault,
                                                  IOServiceMatching("IOPlatformExpertDevice"))
        defer { if service != 0 { IOObjectRelease(service) } }
        guard service != 0,
              let raw = IORegistryEntryCreateCFProperty(service, "IOPlatformUUID" as CFString,
                                                        kCFAllocatorDefault, 0)?
                .takeRetainedValue() as? String, !raw.isEmpty else { return "" }
        #else
        guard let raw = keychainDeviceID() else { return "" }
        #endif
        let digest = SHA256.hash(data: Data("krevon-device\n\(raw)".utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    #if !os(macOS)
    private nonisolated static func keychainDeviceID() -> String? {
        let base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "tv.krevon.device",
            kSecAttrAccount as String: "pairing-device-id",
        ]
        var query = base
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        if SecItemCopyMatching(query as CFDictionary, &out) == errSecSuccess,
           let data = out as? Data, let id = String(data: data, encoding: .utf8), !id.isEmpty {
            return id
        }
        let id = UUID().uuidString
        var add = base
        add[kSecValueData as String] = Data(id.utf8)
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let st = SecItemAdd(add as CFDictionary, nil)
        return st == errSecSuccess ? id : nil
    }
    #endif

    /// The name the server lists this TV under: the player's display
    /// (Bonjour) name, else the Mac's own name.
    static func displayName() -> String {
        let n = SettingsStore.shared.current.bonjourName
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !n.isEmpty { return n }
        let host = DeviceName.current.trimmingCharacters(in: .whitespacesAndNewlines)
        return host.isEmpty ? "Krevon TV" : host
    }

    // MARK: - One turn of the loop

    /// Do one thing; return how long to wait before the next.
    private func step() async -> TimeInterval {
        guard let master = configuredMaster() else {
            publish(.unknown)
            return Self.retrySeconds
        }
        var stored = MasterPairing.stored()
        if let s = stored,
           MasterPairing.normalize(s.master_url) != MasterPairing.normalize(master),
           ServerAddresses.shared.sameServer(s.master_url, master) {
            // Another address of the same server (home ↔ away; the
            // pairing follows the move): the record is brought up to
            // date, not thrown away (2026-12-09).
            try? MasterPairing.store(token: s.token, masterURL: master,
                                     playerID: s.player_id, name: s.name)
            stored = MasterPairing.stored()
        } else if let s = stored,
           MasterPairing.normalize(s.master_url) != MasterPairing.normalize(master) {
            NSLog("[Pairing] this TV now points at a different server — pairing again")
            MasterPairing.clear()
            stored = nil
        }
        if stored != nil {
            return await checkToken(master)
        }
        return await pair(master)
    }

    private func configuredMaster() -> String? {
        guard let m = SettingsStore.shared.current.masterURL, !m.isEmpty else { return nil }
        return m
    }

    private func checkToken(_ master: String) async -> TimeInterval {
        guard let r = await call(master, "/system/pairing/whoami") else {
            return Self.retrySeconds        // unreachable: keep the token
        }
        switch r.status {
        case 200:
            // A phone paired before profiles: still works (as the
            // household) until its person signs in, which it asks for.
            if Self.signsIn(r.json), Self.person(from: r.json) == nil {
                remember(nil)
                publish(.signIn)
                return Self.recheckSeconds
            }
            remember(Self.person(from: r.json))
            publish(.paired)
            return Self.recheckSeconds
        case 401:
            // Only the server's own "not paired" answer drops the
            // token — a 401 from something else in the path (a proxy,
            // a login wall) must not cost the household a re-approval.
            guard Self.isPairingRequired(r.body) else { return Self.retrySeconds }
            NSLog("[Pairing] the server no longer accepts this TV's pairing — asking again")
            MasterPairing.clear()
            return 0
        case 404:
            // A server without pairing: the token is unused.
            publish(.unsupported)
            return Self.recheckSeconds
        default:
            return Self.retrySeconds
        }
    }

    private func pair(_ master: String) async -> TimeInterval {
        guard let st = await call(master, "/system/pairing/status") else {
            publish(.unreachable)
            return Self.retrySeconds
        }
        if st.status == 404 {
            // An older server: nothing is gated, leave everything as it was.
            publish(.unsupported)
            return Self.recheckSeconds
        }
        guard st.status == 200 else {
            publish(.unreachable)
            return Self.retrySeconds
        }
        let required = (st.json?["required"] as? Bool) ?? true
        // A phone: its person signs in (signIn), no code to approve.
        if Self.signsIn(st.json) {
            publish(.signIn, required: required)
            return Self.recheckSeconds
        }

        let myName = Self.displayName()
        guard let rq = await call(master, "/system/pairing/request",
                                  body: ["name": myName, "platform": Self.platform,
                                         "device": Self.deviceID]),
              rq.status == 200,
              let requestID = rq.json?["request_id"] as? String,
              let pollSecret = rq.json?["poll_secret"] as? String else {
            publish(.unreachable, required: required)
            return Self.retrySeconds
        }
        let shownCode = (rq.json?["code"] as? String) ?? ""
        let expiresIn = (rq.json?["expires_in"] as? NSNumber)?.doubleValue ?? 900
        NSLog("%@", "[Pairing] asked the server to pair this TV as '\(myName)' — approve it on the server's Clients page (code \(shownCode))")

        let deadline = Date().addingTimeInterval(expiresIn)
        while !Task.isCancelled && Date() < deadline {
            publish(.waiting, name: myName, code: shownCode, required: required)
            await sleep(Self.pollSeconds)
            // The server URL changed under us, or a token was put in
            // place by hand: start over from the top.
            if configuredMaster() != master || MasterPairing.stored() != nil {
                return 0
            }
            guard let p = await call(master, "/system/pairing/poll",
                                     body: ["request_id": requestID,
                                            "poll_secret": pollSecret]),
                  p.status == 200 else { continue }
            switch p.json?["status"] as? String {
            case "approved":
                guard let token = p.json?["token"] as? String, !token.isEmpty else { continue }
                do {
                    try MasterPairing.store(
                        token: token, masterURL: master,
                        playerID: (p.json?["player_id"] as? String) ?? "",
                        name: myName)
                } catch {
                    // The token is handed over exactly once; without a
                    // place to keep it this TV has to ask again.
                    NSLog("%@", "[Pairing] could not save the pairing (\(error.localizedDescription)) — asking again")
                    publish(.unreachable, required: required)
                    return Self.retrySeconds
                }
                publish(.paired)
                loggedWaiting = false
                NSLog("[Pairing] this TV is now paired with the server")
                if let onPaired {
                    Task { await onPaired() }
                }
                return Self.recheckSeconds
            case "denied":
                publish(.denied, name: myName, required: required)
                NSLog("[Pairing] the server denied this TV's pairing request")
                return Self.deniedRetrySeconds
            case "expired":
                return 0
            default:
                continue
            }
        }
        return 0
    }

    // MARK: - Plumbing

    private func publish(_ s: Status, name: String = "", code: String = "",
                         required: Bool = false) {
        // Assign only on change so SwiftUI isn't invalidated every 5 s.
        if status != s { status = s }
        if self.name != name { self.name = name }
        if self.code != code { self.code = code }
        if self.required != required { self.required = required }
    }

    /// Sleep that `wake()` can cut short.
    private func sleep(_ seconds: TimeInterval) async {
        if wakePending {
            wakePending = false
            return
        }
        guard seconds > 0 else { return }
        let t = Task<Void, Never> {
            try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        }
        sleepTask = t
        await withTaskCancellationHandler {
            await t.value
        } onCancel: {
            t.cancel()
        }
        sleepTask = nil
        wakePending = false
    }

    private struct Reply {
        let status: Int
        let body: Data
        var json: [String: Any]? {
            (try? JSONSerialization.jsonObject(with: body)) as? [String: Any]
        }
    }

    /// GET (no body) or POST JSON to the server. nil = unreachable.
    private func call(_ master: String, _ path: String,
                      body: [String: Any]? = nil) async -> Reply? {
        guard let url = URL(string: master + path) else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 10
        req.cachePolicy = .reloadIgnoringLocalCacheData
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        guard let (data, resp) = try? await session.masterData(for: req),
              let http = resp as? HTTPURLResponse else { return nil }
        return Reply(status: http.statusCode, body: data)
    }

    /// Is this the server's `{"detail": {"pairing_required": true}}`?
    nonisolated static func isPairingRequired(_ body: Data) -> Bool {
        guard let obj = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any],
              let detail = obj["detail"] as? [String: Any] else { return false }
        return (detail["pairing_required"] as? Bool) == true
    }
}
