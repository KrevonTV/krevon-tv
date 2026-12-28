//
//  AwayNet.swift
//  KrevonPlayer — shared with the Apple TV / iPhone app (TV/)
//
//  Away from home (2026-12-12). A Mac, an iPhone or an Apple TV that
//  leaves the house reaches its Krevon server on its owner's own Tailscale
//  network, with no Tailscale app on the device, nothing to sign in to and
//  nothing that runs out. The server, once its owner set it up for that
//  (its Features page, Away from home), hands a paired device a key that
//  works once; with it the app joins the network by itself as
//  "krevon-<its name>" (Tailscale runs inside the app: Vendor/Away, built
//  from the server code's away/applelib) and opens a door on this device
//  only, 127.0.0.1, that leads to the server.
//
//  ServerAddresses tries the door after the server's home addresses: at
//  home nothing changes, and away the app goes through the door. The part
//  that talks to the network only runs while it is needed (a phone at home
//  spends nothing on it): it starts when home doesn't answer and rests
//  when home does.
//
//  Whether this device does it is its owner's choice on the device
//  (Settings; asked once when its server first offers it). Turned off, the
//  server takes the device off the network and the app forgets its place.
//
//  The device's place on the network is a small file. An Apple TV may
//  clear an app's files when it needs room, so there the file is kept in
//  the Keychain as well and put back before a start.
//
//  An invite (2026-12-13) is for a device that has never seen its server
//  (one set up away from home): a code the server's owner made on its
//  Features page and passed on. It holds a key to the owner's network and
//  where the server is there. The app joins the network with it FIRST,
//  reaches the server through the door, shows it the invite and is paired
//  on the spot: making the invite was the approval. `use(invite:)`.
//

import CryptoKit
import Foundation
import Security

@MainActor
@Observable
final class AwayNet {
    static let shared = AwayNet()

    /// The door: the same place on every start, so the address the app
    /// uses for its server stays the same.
    nonisolated static let doorPort: Int32 = 7977
    nonisolated static let doorURL = "http://127.0.0.1:7977"

    /// The owner's answer on this device: nil until asked.
    private(set) var wanted: Bool?
    /// The server says it can keep this device connected away from home.
    private(set) var offered = false
    /// This device on the network ("krevon-den"), once it has a place.
    private(set) var name = ""
    /// Joining or leaving right now.
    private(set) var working = false
    /// The door is open (the app is on the network).
    private(set) var doorOpen = false
    /// What went wrong last, in words ("" when nothing did).
    private(set) var problem = ""

    @ObservationIgnored private let store = UserDefaults.standard
    @ObservationIgnored private var started = false
    @ObservationIgnored private var engineUp = false
    @ObservationIgnored private var opening: Task<String?, Never>?

    private static let wantedKey = "krevon.away.join"
    private static let offerKey = "krevon.away.offer"
    private static let joinedAsKey = "krevon.away.joinedAs"

    /// The name this device last went onto the network under. When the
    /// server says another (the device was renamed), the app goes on
    /// again under the new one, and Tailscale shows it by that from then.
    private var joinedAs: String {
        get { store.string(forKey: Self.joinedAsKey) ?? "" }
        set { store.set(newValue, forKey: Self.joinedAsKey) }
    }

    /// What the server said last about where it is on the network: kept,
    /// because a device that starts away from home has nobody to ask.
    private struct Offer: Codable {
        var server = ""             // "krevon-server.tail1234.ts.net:7979"
        var server_address = ""     // "100.64.0.1:7979"
        var control = ""
        var name = ""               // this device there: "krevon-den"
        var target: String { server.isEmpty ? server_address : server }
    }

    private init() {
        wanted = store.object(forKey: Self.wantedKey) as? Bool
        name = keptOffer?.name ?? ""
    }

    private var keptOffer: Offer? {
        get { store.data(forKey: Self.offerKey).flatMap { try? JSONDecoder().decode(Offer.self, from: $0) } }
        set { store.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: Self.offerKey) }
    }

    // MARK: - This device's place

    private nonisolated static var folder: URL {
        Storage.root.appendingPathComponent("away", isDirectory: true)
    }

    private nonisolated static var placeFile: URL {
        folder.appendingPathComponent("tailscaled.state")
    }

    /// This device has joined before and can come back by itself.
    var hasPlace: Bool {
        if FileManager.default.fileExists(atPath: Self.placeFile.path) { return true }
        #if os(tvOS)
        return PlaceKeeper.load() != nil
        #else
        return false
        #endif
    }

    /// On, joined, and the server's place known: the door can be opened.
    var usable: Bool {
        wanted == true && hasPlace && !(keptOffer?.target ?? "").isEmpty
    }

    /// The server is being reached through the door right now.
    var inUse: Bool {
        MasterPairing.normalize(SettingsStore.shared.current.masterURL) == MasterPairing.normalize(Self.doorURL)
    }

    // MARK: - Start

    /// Once, when the app starts following its server (ServerAddresses):
    /// ask what the server offers now and again every hour, and join if
    /// the owner said yes and the device has no place yet.
    func start() {
        guard !started else { return }
        started = true
        Task { [weak self] in
            while !Task.isCancelled {
                await self?.refreshOffer()
                if let me = self, me.wanted == true, !me.hasPlace, me.offered, !me.working {
                    await me.join()
                }
                try? await Task.sleep(for: .seconds(3600))
            }
        }
    }

    private func serverURL(_ path: String) -> URL? {
        guard let base = SettingsStore.shared.current.masterURL?.trimmingCharacters(in: .whitespacesAndNewlines),
              !base.isEmpty, MasterPairing.stored() != nil else { return nil }
        return URL(string: (base.hasSuffix("/") ? String(base.dropLast()) : base) + path)
    }

    /// This device's own name, as its owner set it (Settings, Player
    /// name), for the server: it lists every Apple TV as "Apple TV", and
    /// the name on the network comes from this one ("krevon-kira-nerys").
    private static var ownName: Data {
        let name = SettingsStore.shared.current.bonjourName.trimmingCharacters(in: .whitespacesAndNewlines)
        return (try? JSONSerialization.data(withJSONObject: ["name": name])) ?? Data("{}".utf8)
    }

    private struct OfferAnswer: Decodable {
        var offered: Bool?
        var server: String?
        var server_address: String?
        var control: String?
        var name: String?
        var key: String?
    }

    private func keep(_ answer: OfferAnswer) {
        var offer = keptOffer ?? Offer()
        offer.server = answer.server ?? ""
        offer.server_address = answer.server_address ?? ""
        offer.control = answer.control ?? ""
        if let n = answer.name, !n.isEmpty { offer.name = n }
        keptOffer = offer
        name = offer.name
    }

    /// Ask the server whether it can keep this device connected away from
    /// home, and where it is on the network. A server that can't be asked
    /// (away from home) leaves what it said last.
    func refreshOffer() async {
        guard let url = serverURL("/system/away/offer") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 10
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = Self.ownName
        guard let (data, response) = try? await URLSession.shared.masterData(for: request),
              let code = (response as? HTTPURLResponse)?.statusCode else { return }
        guard code == 200, let answer = try? JSONDecoder().decode(OfferAnswer.self, from: data) else {
            // An older server (no such route), or this device isn't paired.
            if code == 401 || code == 403 || code == 404 || code == 405 { offered = false }
            return
        }
        offered = answer.offered == true
        if offered { keep(answer) }
        await takeNewNameIfRenamed()
    }

    /// The device was renamed in Settings: tell the server now, and go by
    /// the new name on the network.
    func nameChanged() {
        Task { await refreshOffer() }
    }

    /// Renamed since it last went onto the network: on again under the new
    /// name (the same device there, with no new key), and back to rest if
    /// it was resting.
    private func takeNewNameIfRenamed() async {
        // (A device that joined before this was kept has no name on record:
        // it goes on once under the name the server says.)
        guard wanted == true, hasPlace, !working, let offer = keptOffer, !offer.name.isEmpty,
              offer.name != joinedAs else { return }
        working = true
        defer { working = false }
        let wasUp = engineUp
        await Engine.stop()
        engineUp = false
        doorOpen = false
        Self.putPlaceBack()
        let state = await Engine.start(name: offer.name, key: "", control: offer.control, wait: 15)
        guard state.state == "Running" else {
            await Engine.stop()
            return                                   // tried again at the next start or the next hour
        }
        engineUp = true
        joinedAs = offer.name
        Self.keepPlace()
        NSLog("%@", "[AwayNet] renamed: on the network as \(state.name) now")
        if wasUp || inUse {
            doorOpen = await Engine.door(to: offer.target) > 0
        } else {
            rest()
        }
    }

    /// The question is due: the server offers it and nobody has answered
    /// on this device.
    var askDue: Bool { offered && wanted == nil && MasterPairing.stored() != nil }

    // MARK: - The owner's answer

    /// Yes or no, from Settings or the one question. Yes joins; no leaves.
    func set(wanted yes: Bool) {
        wanted = yes
        store.set(yes, forKey: Self.wantedKey)
        problem = ""
        Task {
            if yes {
                await refreshOffer()
                if !hasPlace { await join() }
            } else {
                await leave()
            }
        }
    }

    /// Join the owner's network with a key from the server. The server
    /// must answer (at home, or wherever the device reaches it now).
    private func join() async {
        guard !working, let url = serverURL("/system/away/join") else { return }
        working = true
        defer { working = false }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 30
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = Self.ownName
        guard let (data, response) = try? await URLSession.shared.masterData(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let answer = try? JSONDecoder().decode(OfferAnswer.self, from: data),
              let key = answer.key, !key.isEmpty else {
            problem = "It joins the next time this device reaches its server."
            return
        }
        keep(answer)
        guard let offer = keptOffer, !offer.name.isEmpty else { return }
        await Engine.stop()
        engineUp = false
        doorOpen = false
        let state = await Engine.start(name: offer.name, key: key, control: offer.control, wait: 45)
        guard state.state == "Running" else {
            problem = state.error.isEmpty ? "It couldn't join your network just now." : state.error
            await Engine.stop()
            return
        }
        engineUp = true
        problem = ""
        joinedAs = offer.name
        Self.keepPlace()
        NSLog("%@", "[AwayNet] on the network as \(state.name)")
        // At home the door isn't needed: rest until it is.
        if !inUse, ServerAddresses.shared.currentKind == "home" { rest() }
    }

    /// The owner said no after all: the server takes this device off the
    /// network (asked first, while it can still be reached), and the app
    /// signs out and forgets its place.
    private func leave() async {
        guard hasPlace || engineUp else { return }
        working = true
        defer { working = false }
        if let url = serverURL("/system/away/leave") {
            var request = URLRequest(url: url)
            request.httpMethod = "POST"
            request.timeoutInterval = 10
            _ = try? await URLSession.shared.masterData(for: request)
        }
        if !engineUp, usable, let offer = keptOffer {
            _ = await Engine.start(name: offer.name, key: "", control: offer.control, wait: 8)
        }
        await Engine.logout()
        engineUp = false
        doorOpen = false
        joinedAs = ""
        Self.forgetPlace()
        await ServerAddresses.shared.doorClosedForGood()
    }

    // MARK: - The door

    /// The door, opened if it can be: the app comes back onto the network
    /// as the device it joined as, and the door leads to the server. nil
    /// when this device isn't set up for it or the network doesn't come up.
    func open() async -> String? {
        if let opening { return await opening.value }
        let task = Task<String?, Never> { [weak self] in await self?.openNow() }
        opening = task
        let door = await task.value
        opening = nil
        return door
    }

    private func openNow() async -> String? {
        guard usable, let offer = keptOffer else { return nil }
        if !engineUp {
            Self.putPlaceBack()
            let state = await Engine.start(name: offer.name, key: "", control: offer.control, wait: 15)
            guard state.state == "Running" else {
                if state.state == "NeedsLogin" {
                    // Its place is gone from the network (removed there, or
                    // unpaired): joined afresh the next time the server answers.
                    Self.forgetPlace()
                    problem = "It joins again the next time this device reaches its server."
                }
                await Engine.stop()
                return nil
            }
            engineUp = true
            joinedAs = offer.name
            Self.keepPlace()
        }
        let port = await Engine.door(to: offer.target)
        let wasOpen = doorOpen
        doorOpen = port > 0
        // An app that starts on the door asks its server who it is before
        // the door is open, and would wait out a minute before asking
        // again (seen 2026-12-13): it asks now.
        if doorOpen, !wasOpen, inUse { PairingAgent.shared.wake() }
        return doorOpen ? Self.doorURL : nil
    }

    /// The app came back to the front: the system closes what an app was
    /// listening on while it was away, so the door is opened again.
    func appBecameActive() async {
        guard engineUp, let offer = keptOffer else { return }
        doorOpen = await Engine.door(to: offer.target) > 0
    }

    /// At home: off the network until it is needed again (the device's
    /// place is kept).
    func rest() {
        guard engineUp, !inUse else { return }
        engineUp = false
        doorOpen = false
        Task { await Engine.stop() }
    }

    // MARK: - An invite: a device that has never seen its server

    /// What an invite holds.
    struct Invite: Sendable {
        let key: String         // one device onto the owner's network, once
        let server: String      // the server there: "krevon-server.tail1234.ts.net:7979"
        let control: String     // only for a network that is not Tailscale's own
    }

    private nonisolated static let inviteFront = "KRV1-"
    private nonisolated static let inviteLink = "krevon://invite/"

    /// An invite that arrived as a link (a scanned picture opens the app
    /// with it): taken by the screen that chooses a server, when it is up.
    var arrivedInvite: String?

    /// The app was opened with a link: an invite's is kept for the
    /// server-choosing screen. A device that has its server leaves it.
    func opened(link url: URL) {
        guard url.scheme?.lowercased() == "krevon", url.host()?.lowercased() == "invite" else { return }
        guard (UserDefaults.standard.string(forKey: "serverURL") ?? "").isEmpty else {
            NSLog("[AwayNet] an invite link arrived, but this device has its server already")
            return
        }
        arrivedInvite = url.absoluteString
    }

    /// Does this text look like an invite (typed or pasted where a
    /// server's address is also taken)?
    nonisolated static func looksLikeInvite(_ text: String) -> Bool {
        let t = text.filter { !$0.isWhitespace }.lowercased()
        return t.hasPrefix(inviteFront.lowercased()) || t.hasPrefix(inviteLink)
    }

    /// Read an invite as it arrives: with the link's front (a scanned
    /// picture, a tapped link), with the line breaks and spaces a message
    /// added. nil and the words to show when it isn't one, or is cut off.
    nonisolated static func read(invite text: String) -> (invite: Invite?, problem: String) {
        let notOne = "That isn't a Krevon invite. An invite starts with KRV1-."
        let cutOff = "That invite isn't complete. Copy all of it, from KRV1- to its last letter."
        var code = text.filter { !$0.isWhitespace }
        if code.lowercased().hasPrefix(inviteLink) { code = String(code.dropFirst(inviteLink.count)) }
        guard code.uppercased().hasPrefix(inviteFront) else { return (nil, notOne) }
        code = String(code.dropFirst(inviteFront.count))
        guard let dash = code.lastIndex(of: "-") else { return (nil, cutOff) }
        let body = String(code[code.startIndex..<dash])
        let check = String(code[code.index(after: dash)...]).lowercased()
        var b64 = body.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        b64 += String(repeating: "=", count: (4 - b64.count % 4) % 4)
        guard !body.isEmpty, let packed = Data(base64Encoded: b64), let all = String(data: packed, encoding: .utf8),
              SHA256.hash(data: packed).map({ String(format: "%02x", $0) }).joined().hasPrefix(check), check.count == 4
        else { return (nil, cutOff) }
        let parts = all.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
        guard parts.count >= 2, !parts[0].isEmpty, parts[1].contains(":") else { return (nil, cutOff) }
        return (Invite(key: parts[0], server: parts[1], control: parts.count > 2 ? parts[2] : ""), "")
    }

    /// What the device shows the server to use its invite: made from the
    /// key, so the key itself only ever goes to the network.
    private nonisolated static func inviteToken(_ key: String) -> String {
        SHA256.hash(data: Data(("krevon-invite:" + key).utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// A name as a device on the network can have it: "krevon-" and the
    /// device's own name in lower-case letters, digits and hyphens.
    private nonisolated static func networkName(_ own: String) -> String {
        var out = ""
        for ch in own.lowercased().unicodeScalars {
            let ok = (ch.value >= 97 && ch.value <= 122) || (ch.value >= 48 && ch.value <= 57) || ch == "-"
            if ok { out.unicodeScalars.append(ch) } else if !out.hasSuffix("-") { out += "-" }
        }
        out = out.trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        if out.hasPrefix("krevon-") { out = String(out.dropFirst(7)) }
        let name = "krevon-" + (out.isEmpty ? "tv" : out)
        return String(name.prefix(63)).trimmingCharacters(in: CharacterSet(charactersIn: "-"))
    }

    private struct InviteAnswer: Decodable {
        struct Who: Decodable { var id: String?; var name: String?; var colour: String? }
        var token: String?
        var player_id: String?
        var name: String?
        var offer: OfferAnswer?
        var user: Who?
        var detail: String?
    }

    /// Use an invite on a device that has no server yet: join the owner's
    /// network with its key, reach the server through the door, show it
    /// the invite and keep the pairing it answers with. Returns "" when
    /// the device is paired (its server's address is then the door,
    /// `doorURL`), else what to tell the person.
    func use(invite text: String) async -> String {
        let read = Self.read(invite: text)
        guard let invite = read.invite else { return read.problem }
        guard !working else { return "Still working on it. Give it a moment." }
        working = true
        defer { working = false }
        problem = ""
        // Whatever place this device had (another server's): not this one.
        await Engine.stop()
        engineUp = false
        doorOpen = false
        Self.forgetPlace()
        let own = PairingAgent.displayName()
        var went = Self.networkName(own)
        let state = await Engine.start(name: went, key: invite.key, control: invite.control, wait: 45)
        guard state.state == "Running" else {
            NSLog("%@", "[AwayNet] invite: could not join (\(state.state) \(state.error))")
            await Engine.stop()
            Self.forgetPlace()
            return "This device couldn't join with that invite. It may have been used already, or have run out. "
                 + "Ask for a new one, and check this device is online."
        }
        func giveUp(_ words: String) async -> String {
            await Engine.logout()
            Self.forgetPlace()
            return words
        }
        guard await Engine.door(to: invite.server) > 0,
              let url = URL(string: Self.doorURL + "/system/away/invite/redeem") else {
            return await giveUp("This device joined, but couldn't open its way to the server. Try again in a moment.")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try? JSONSerialization.data(withJSONObject: [
            "token": Self.inviteToken(invite.key), "name": own,
            "platform": PairingAgent.platform, "device": PairingAgent.deviceID])
        // The way to the server can take a few seconds to come up on a new network.
        var got: (Data, URLResponse)?
        for attempt in 0..<4 {
            got = try? await URLSession.shared.data(for: request)
            if got != nil { break }
            try? await Task.sleep(for: .seconds(attempt < 2 ? 2 : 4))
        }
        guard let (data, response) = got, let code = (response as? HTTPURLResponse)?.statusCode else {
            return await giveUp("This device joined, but the server didn't answer. Check the server is on, and try again.")
        }
        let answer = try? JSONDecoder().decode(InviteAnswer.self, from: data)
        guard code == 200, let answer, let token = answer.token, !token.isEmpty else {
            let said = answer?.detail ?? ""
            return await giveUp(said.isEmpty ? "The server didn't take that invite (\(code)). Ask for a new one." : said)
        }
        do {
            try MasterPairing.store(token: token, masterURL: Self.doorURL, playerID: answer.player_id ?? "", name: own)
            try SettingsStore.shared.update { $0.masterURL = Self.doorURL }
        } catch {
            return await giveUp("This device couldn't keep its pairing (\(error.localizedDescription)).")
        }
        // The server's place on the network, kept for every later start,
        // and the owner's yes: an invite is one.
        var offer = Offer()
        offer.server = (answer.offer?.server).flatMap { $0.isEmpty ? nil : $0 } ?? invite.server
        offer.server_address = answer.offer?.server_address ?? ""
        offer.control = (answer.offer?.control).flatMap { $0.isEmpty ? nil : $0 } ?? invite.control
        offer.name = (answer.name).flatMap { $0.isEmpty ? nil : $0 } ?? went
        // The server lists it under another name than the one it went on
        // under (an invite made for "Mom's iPhone"): on again under that
        // one now, before anything else uses the door.
        if offer.name != went {
            await Engine.stop()
            let again = await Engine.start(name: offer.name, key: "", control: offer.control, wait: 20)
            if again.state == "Running" {
                went = offer.name
            } else {
                await Engine.stop()
                _ = await Engine.start(name: went, key: "", control: offer.control, wait: 20)
            }
            _ = await Engine.door(to: offer.target)
        }
        keptOffer = offer
        name = offer.name
        offered = true
        wanted = true
        store.set(true, forKey: Self.wantedKey)
        joinedAs = went
        engineUp = true
        doorOpen = true
        Self.keepPlace()
        UserDefaults.standard.set(Self.doorURL, forKey: "serverURL")
        if let who = answer.user, let id = who.id, !id.isEmpty {
            PairingAgent.shared.invited(as: .init(id: id, name: who.name ?? "", colour: who.colour ?? ""))
        }
        NSLog("%@", "[AwayNet] invite: paired, on the network as \(went)")
        return ""
    }

    // MARK: - The question, asked once

    static var questionTitle: String {
        #if os(tvOS)
        "Use this Apple TV away from home?"
        #elseif os(iOS)
        "Use Krevon away from home?"
        #else
        "Use this TV away from home?"
        #endif
    }

    static let questionText = "Your Krevon server can keep this device connected to it anywhere: at the "
        + "office, on holiday, at a friend's house. It joins your own private network through the server "
        + "by itself; there is nothing to sign in to and nothing to renew. You can change this any time "
        + "in Settings, under This Player."

    // MARK: - What Settings says

    var describe: String {
        guard wanted == true else {
            return offered ? "Off — reaches its server at home only"
                           : "Off — your server isn't set up for it yet (its Features page, Away from home)"
        }
        if working { return "On — joining your network…" }
        if hasPlace {
            let who = name.isEmpty ? "" : ", as \(name)"
            return inUse ? "On — reaching your server from away\(who)"
                         : "On — reaches its server anywhere\(who)"
        }
        if !problem.isEmpty { return "On — \(problem)" }
        return offered ? "On — joining your network…"
                       : "On — waiting for your server: Away from home isn't set up there yet"
    }

    // MARK: - Keeping the place (Apple TV)

    private nonisolated static func keepPlace() {
        #if os(tvOS)
        if let data = try? Data(contentsOf: placeFile), !data.isEmpty { PlaceKeeper.save(data) }
        #endif
    }

    private nonisolated static func putPlaceBack() {
        #if os(tvOS)
        guard !FileManager.default.fileExists(atPath: placeFile.path), let data = PlaceKeeper.load() else { return }
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try? data.write(to: placeFile, options: .atomic)
        #endif
    }

    private nonisolated static func forgetPlace() {
        try? FileManager.default.removeItem(at: folder)
        #if os(tvOS)
        PlaceKeeper.remove()
        #endif
    }

    // MARK: - The library (Vendor/Away), off the main thread

    private struct EngineState: Decodable, Sendable {
        var state = "Off"
        var name = ""
        var error = ""
    }

    private enum Engine {
        static func status() -> EngineState {
            guard let raw = KrevonAwayStatus() else { return EngineState() }
            defer { KrevonAwayFree(raw) }
            let data = Data(String(cString: raw).utf8)
            return (try? JSONDecoder().decode(EngineState.self, from: data)) ?? EngineState()
        }

        /// Start, and wait up to `wait` seconds to be on the network.
        static func start(name: String, key: String, control: String, wait: Double) async -> EngineState {
            let folder = AwayNet.folder.path
            return await Task.detached(priority: .utility) {
                _ = KrevonAwayStart(folder, name, key, control)
                var last = EngineState()
                let end = Date().addingTimeInterval(wait)
                while Date() < end {
                    last = status()
                    if last.state == "Running" || !last.error.isEmpty { break }
                    // No key and no place: it would wait for a sign-in nobody is asked for.
                    if last.state == "NeedsLogin" && key.isEmpty { break }
                    try? await Task.sleep(for: .milliseconds(300))
                }
                return last
            }.value
        }

        static func door(to target: String) async -> Int32 {
            await Task.detached(priority: .utility) { KrevonAwayDoor(target, AwayNet.doorPort) }.value
        }

        static func stop() async {
            await Task.detached(priority: .utility) { KrevonAwayStop() }.value
        }

        static func logout() async {
            await Task.detached(priority: .utility) { KrevonAwayLogout() }.value
        }
    }
}

#if os(tvOS)
/// The device's place on the network, in the Keychain (an Apple TV may
/// clear an app's files).
private enum PlaceKeeper {
    private static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "tv.krevon.away",
        kSecAttrAccount as String: "place",
    ]

    static func save(_ data: Data) {
        let status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecItemNotFound {
            var add = query
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
            SecItemAdd(add as CFDictionary, nil)
        }
    }

    static func load() -> Data? {
        var ask = query
        ask[kSecReturnData as String] = true
        ask[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(ask as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    static func remove() {
        SecItemDelete(query as CFDictionary)
    }
}
#endif
