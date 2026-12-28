//
//  MasterPairing.swift
//  KrevonPlayer
//
//  This TV's pairing with its Krevon server (2026-11-28).
//
//  The server no longer hands its database, station configs or the
//  media-library key to anyone who can reach its port: a TV has to be
//  PAIRED first. The TV asks, shows a 4-digit code, an admin approves
//  it on the server's Clients page, and the TV collects a long random
//  token — once. From then on every request this app makes to the
//  server carries it in `X-Krevon-Player-Token`.
//
//  This file is the token's home and the ONE place the header is put
//  on a request:
//
//    * the store — ~/Library/Application Support/KrevonPlayer/
//      master_pairing.json, 0600, separate from settings.json (which
//      gets shared and backed up). A token belongs to the server URL
//      it was issued by; pointed at a different server it is not sent
//      and the agent discards it.
//    * `MasterPairing.stamp(_:)` — adds the header when the request's
//      scheme + host + port are the configured server's, and REMOVES
//      it otherwise. Every call site reaches it through
//      `URLSession.masterData(for:)` / `masterData(relaying:for:)`.
//
//  The handshake itself lives in PairingAgent.swift. Mac counterpart
//  of the Linux player's krevon/master_pairing.py + cf_access.py.
//

import Foundation
import Observation

enum MasterPairing {

    static let tokenHeader = "X-Krevon-Player-Token"
    /// The same proof as a cookie, for this Mac's web view: a page's own
    /// requests (pictures, sound) take no header (WebChannelView).
    static let tokenCookie = "krevon_player_token"

    /// On-disk shape — same keys as the Linux player's
    /// runtime/master_pairing.json so a token issued by hand on the
    /// server (`issue_token`) can be dropped in on either platform.
    struct Stored: Codable, Equatable, Sendable {
        var token: String
        var master_url: String
        var player_id: String
        var name: String
        var paired_at: Double

        init(token: String, master_url: String, player_id: String,
             name: String, paired_at: Double) {
            self.token = token
            self.master_url = master_url
            self.player_id = player_id
            self.name = name
            self.paired_at = paired_at
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            token = try c.decodeIfPresent(String.self, forKey: .token) ?? ""
            master_url = try c.decodeIfPresent(String.self, forKey: .master_url) ?? ""
            player_id = try c.decodeIfPresent(String.self, forKey: .player_id) ?? ""
            name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
            paired_at = try c.decodeIfPresent(Double.self, forKey: .paired_at) ?? 0
        }
    }

    // MARK: - Store

    /// Cached copy of the file. Reference type behind a lock so any
    /// thread (Vapor event loops, URLSession delegates, the main
    /// actor) can ask for the token.
    private final class Cache: @unchecked Sendable {
        let lock = NSLock()
        var value: Stored?
        var mtime: Date?
        var checked: Date = .distantPast
    }
    private static let cache = Cache()

    /// The stored pairing, or nil. Re-read when the file changes (at
    /// most every 2 s) so a token installed by hand takes effect
    /// without an app restart.
    static func stored() -> Stored? {
        cache.lock.lock()
        defer { cache.lock.unlock() }
        let now = Date()
        if now.timeIntervalSince(cache.checked) < 2 { return cache.value }
        cache.checked = now
        let file = Storage.masterPairingFile
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: file.path),
              let mtime = attrs[.modificationDate] as? Date else {
            cache.value = nil
            cache.mtime = nil
            return nil
        }
        if mtime == cache.mtime { return cache.value }
        cache.mtime = mtime
        if let data = try? Data(contentsOf: file),
           let s = try? JSONDecoder().decode(Stored.self, from: data),
           !s.token.isEmpty {
            cache.value = s
        } else {
            NSLog("[Pairing] master_pairing.json is unreadable or has no token — ignoring it")
            cache.value = nil
        }
        return cache.value
    }

    /// Persist a freshly issued token. Created 0600 from the first
    /// byte (open(2) with the mode, then rename) — never readable by
    /// other users even for an instant.
    static func store(token: String, masterURL: String,
                      playerID: String, name: String) throws {
        let record = Stored(token: token, master_url: masterURL,
                            player_id: playerID, name: name,
                            paired_at: Date().timeIntervalSince1970)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(record)
        try Storage.ensureDirectories()
        let file = Storage.masterPairingFile
        let tmp = file.path + ".tmp"
        let fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0o600)
        guard fd >= 0 else {
            throw CocoaError(.fileWriteNoPermission)
        }
        // A leftover .tmp from an older run keeps its old mode.
        _ = fchmod(fd, 0o600)
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        try handle.write(contentsOf: data)
        try handle.close()
        guard rename(tmp, file.path) == 0 else {
            throw CocoaError(.fileWriteUnknown)
        }
        cache.lock.lock()
        cache.value = record
        cache.mtime = (try? FileManager.default.attributesOfItem(atPath: file.path))?[.modificationDate] as? Date
        cache.checked = Date()
        cache.lock.unlock()
    }

    /// Forget the pairing (the server revoked it, or this TV now
    /// points at a different server).
    static func clear() {
        try? FileManager.default.removeItem(at: Storage.masterPairingFile)
        cache.lock.lock()
        cache.value = nil
        cache.mtime = nil
        cache.checked = Date()
        cache.lock.unlock()
    }

    // MARK: - Which requests are "to the server"

    /// Lowercased, no trailing slash — the same cosmetic normalising
    /// the media-secret binding uses, so "http://Box:7979/" and
    /// "http://box:7979" are one server.
    static func normalize(_ url: String?) -> String {
        var s = (url ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        while s.hasSuffix("/") { s.removeLast() }
        return s
    }

    /// The configured server URL, normalised; "" when none is set.
    static var currentMasterURL: String {
        normalize(SettingsStore.shared.current.masterURL)
    }

    private static func effectivePort(_ url: URL) -> Int {
        if let p = url.port { return p }
        return (url.scheme ?? "").lowercased() == "https" ? 443 : 80
    }

    /// True when `url` is addressed to the configured server: same
    /// scheme, host AND port. A different port on the same machine is
    /// a different service; a URL carrying userinfo is refused
    /// outright (`http://user@evil@server/` parses with host=server
    /// but connects elsewhere — the PortalProxy 2026-05-03 finding).
    static func isMaster(_ url: URL?) -> Bool {
        guard let url,
              url.user == nil, url.password == nil,
              let raw = SettingsStore.shared.current.masterURL,
              let master = URL(string: raw),
              let masterHost = master.host?.lowercased(), !masterHost.isEmpty,
              let host = url.host?.lowercased(),
              host == masterHost,
              let scheme = url.scheme?.lowercased(),
              scheme == (master.scheme ?? "http").lowercased()
        else { return false }
        return effectivePort(url) == effectivePort(master)
    }

    /// This TV's token, but only for a request to the server that
    /// issued it — and never on a path with "." / ".." segments.
    /// Several requests carry a caller-supplied id in their path
    /// (/watch-progress/{uuid} …); a tunnel in front of the server
    /// may resolve "../" before the server routes it, which would
    /// aim this TV's identity at an endpoint we never meant to call.
    /// Nothing this app asks for itself has such a segment.
    static func token(for url: URL?) -> String? {
        guard let url, isMaster(url), wirePath(url) != nil,
              let s = stored(),
              normalize(s.master_url) == currentMasterURL else { return nil }
        return s.token
    }

    /// `url`'s path as the server will see it (see `normalizedPath`),
    /// nil when it has dot segments.
    private static func wirePath(_ url: URL) -> String? {
        // The path as it goes on the wire, not URL.path (already
        // decoded once).
        let raw = URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedPath
            ?? url.path
        return normalizedPath(raw)
    }

    // MARK: - The choke point

    /// THE place `X-Krevon-Player-Token` is added. Sets it when the
    /// request goes to the configured server and this TV is paired
    /// with it; clears it in every other case, so a token can never
    /// ride along to another host (or be smuggled in by a caller whose
    /// request we are relaying).
    /// The person the requests made inside `$actingFor.withValue` are
    /// for, in place of this TV's own (2026-12-12): a queue a phone handed
    /// to this TV ("Play on a TV") plays for the phone's person, so its
    /// plays are theirs, whoever is signed in here. Set only by the TV's
    /// own music code, never from a header of a request it relays.
    @TaskLocal static var actingFor: String?

    static func stamp(_ request: inout URLRequest) {
        let tok = token(for: request.url)
        request.setValue(tok, forHTTPHeaderField: tokenHeader)
        // The person this TV's TV Shows, Music and Movies are for
        // (profiles, 2026-12-10): only with the token (the server only
        // takes it from a paired device). A phone's person is its sign-in,
        // so a phone sends none.
        #if os(iOS)
        request.setValue(nil, forHTTPHeaderField: TVPerson.header)
        #else
        request.setValue(tok == nil ? nil : (actingFor ?? TVPerson.currentID), forHTTPHeaderField: TVPerson.header)
        #endif
    }

    /// Follows a redirect only with the header re-decided for the new
    /// address: URLSession copies custom headers onto the redirected
    /// request, which would hand the token to whatever host a redirect
    /// points at.
    final class RedirectGuard: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
        /// Relayed requests (see `masterData(relaying:for:)`) never
        /// carry the token across a redirect at all.
        let relay: Bool
        init(relay: Bool) { self.relay = relay }

        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest,
                        completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            var next = request
            if relay {
                next.setValue(nil, forHTTPHeaderField: MasterPairing.tokenHeader)
            } else {
                MasterPairing.stamp(&next)
            }
            completionHandler(next)
        }
    }
    static let redirectGuard = RedirectGuard(relay: false)
    static let relayRedirectGuard = RedirectGuard(relay: true)

    // MARK: - Relays

    /// A request path as the server will see it: percent-decoded,
    /// backslashes as slashes, repeated slashes collapsed, lowercased.
    /// Returns nil when it contains a "." / ".." segment — a tunnel in
    /// front of the server may resolve those, so what the server
    /// finally routes is not what we checked.
    static func normalizedPath(_ rawPath: String) -> String? {
        var p = rawPath
        if let q = p.firstIndex(where: { $0 == "?" || $0 == "#" }) {
            p = String(p[..<q])
        }
        // Decode until stable (bounded) so %2573ystem can't hide
        // "system" behind a second layer of escaping.
        for _ in 0..<3 {
            guard let d = p.removingPercentEncoding, d != p else { break }
            p = d
        }
        p = p.replacingOccurrences(of: "\\", with: "/")
        let parts = p.split(separator: "/", omittingEmptySubsequences: true)
        if parts.contains(where: { $0 == "." || $0 == ".." }) { return nil }
        return "/" + parts.joined(separator: "/").lowercased()
    }

    /// May a request this Mac RELAYS for someone else carry the token?
    ///
    /// The local server answers the whole network, and several of its
    /// routes pass a caller's path straight through to the server. With
    /// the token attached that would lend this TV's identity to anyone
    /// who asks: the gated downloads (/system/db/dump, /system/confs,
    /// /system/credentials/media) and the first-time PIN choices a
    /// paired TV is trusted with (…/setup-pin). So:
    ///   * /system/** never — this TV's own sync goes through
    ///     MasterClient, not a relay;
    ///   * /updates/** never — the server gives Mac player builds to
    ///     paired TVs only, and this TV's own updater asks for them
    ///     itself (decision 2026-11-28);
    ///   * …/setup-pin only when the caller is this Mac itself;
    ///   * anything with dot segments never (as for every request).
    static func relayMayCarryToken(to url: URL?, callerIsThisMac: Bool) -> Bool {
        guard let url, let path = wirePath(url) else { return false }
        if path == "/system" || path.hasPrefix("/system/") { return false }
        if path == "/updates" || path.hasPrefix("/updates/") { return false }
        if path.hasSuffix("/setup-pin") { return callerIsThisMac }
        return true
    }
}

// MARK: - URLSession entry points

extension URLSession {

    /// `data(for:)` for any request that may be addressed to the Krevon
    /// server. Identical to `data(for:)` except that the pairing token
    /// is attached when (and only when) the request really goes to the
    /// configured server. Safe to use for other hosts — they get no
    /// token. 2026-11-28.
    func masterData(for request: URLRequest) async throws -> (Data, URLResponse) {
        var req = request
        MasterPairing.stamp(&req)
        return try await data(for: req, delegate: MasterPairing.redirectGuard)
    }

    /// `data(from:)` counterpart of `masterData(for:)`.
    func masterData(from url: URL) async throws -> (Data, URLResponse) {
        try await masterData(for: URLRequest(url: url))
    }

    /// For the local server's forwarding routes: the request is made
    /// on behalf of whoever called us, so the token goes along only
    /// where `MasterPairing.relayMayCarryToken` allows it.
    func masterData(relaying request: URLRequest,
                    callerIsThisMac: Bool) async throws -> (Data, URLResponse) {
        var req = request
        MasterPairing.stamp(&req)
        if !MasterPairing.relayMayCarryToken(to: req.url, callerIsThisMac: callerIsThisMac) {
            req.setValue(nil, forHTTPHeaderField: MasterPairing.tokenHeader)
        }
        return try await data(for: req, delegate: MasterPairing.relayRedirectGuard)
    }
}

// MARK: - Who's watching (profiles, 2026-12-10)

/// The person a TV's TV Shows, Music and Movies are for (docs/profiles-scope.md
/// on the server): chosen the first time one of them opens, kept until
/// switched (Settings → Who's Watching). Everything else on the TV is the
/// household's. The server knows them from `X-Krevon-Profile` (stamp).
@MainActor
@Observable
final class TVPerson {
    static let shared = TVPerson()
    nonisolated static let header = "X-Krevon-Profile"
    nonisolated private static let key = "krevon.tvPerson"

    struct Person: Codable, Equatable, Identifiable, Sendable {
        let id: String
        let name: String
        let colour: String
        /// Where the server keeps their photo ("" or nil for none): what
        /// "Who's watching?" shows in place of their initial.
        var photo: String? = nil
    }

    private(set) var person: Person? = TVPerson.stored()
    /// The people a picker shows (the server's /auth/profiles).
    private(set) var people: [Person] = []
    private(set) var loaded = false

    private init() {}

    nonisolated private static func stored() -> Person? {
        guard let d = UserDefaults.standard.data(forKey: key) else { return nil }
        return try? JSONDecoder().decode(Person.self, from: d)
    }

    /// The chosen person's id, for every request (stamp).
    nonisolated static var currentID: String? { stored()?.id }

    /// Does the screen have to ask first? (More than one person, none
    /// chosen; one person is chosen without asking.)
    var needsAsk: Bool { loaded && person == nil && people.count > 1 }

    /// The people, from the server. One person: chosen. The chosen one
    /// gone from the server: forgotten (asked again).
    func load() async {
        guard let base = SettingsStore.shared.current.masterURL, !base.isEmpty,
              let url = URL(string: base.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/auth/profiles")
        else { loaded = true; return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        if let (data, resp) = try? await URLSession.shared.masterData(for: req),
           (resp as? HTTPURLResponse)?.statusCode == 200,
           let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
           let rows = json["profiles"] as? [[String: Any]] {
            people = rows.compactMap { r in
                guard let id = r["id"] as? String, !id.isEmpty else { return nil }
                return Person(id: id, name: (r["name"] as? String) ?? "", colour: (r["colour"] as? String) ?? "",
                              photo: r["photo"] as? String)
            }
            if let p = person, !people.contains(where: { $0.id == p.id }) { choose(nil) }
            if person == nil, people.count == 1 { choose(people[0]) }
        }
        loaded = true
    }

    func choose(_ p: Person?) {
        person = p
        if let p, let d = try? JSONEncoder().encode(p) {
            UserDefaults.standard.set(d, forKey: Self.key)
        } else {
            UserDefaults.standard.removeObject(forKey: Self.key)
        }
    }
}
