//
//  VideoPlayer.swift
//  KrevonPlayer
//
//  libmpv-based playback engine — third pivot of the night, hopefully
//  the last. Uses the same engine the Linux/Python player uses (which
//  is rock-solid for our exact use case), linked directly into the
//  Swift app via libmpv's C API.
//
//  Why libmpv directly (not subprocess, not wrapper):
//   - Full codec coverage (mkv, weird containers, all of ffmpeg's range)
//     — eliminates the AVPlayer codec restriction that was forcing
//     Handbrake-everything UX
//   - Same engine bedroom uses (proven works for Krevon's slice pattern)
//   - In-process — no IPC, no subprocess crash isolation issues
//   - IINA uses this exact pattern; well-documented reference
//   - Subprocess attempt earlier this night failed because of
//     wrong loadfile mode (`replace` instead of `append`) AND IPC
//     fragility, NOT because of mpv itself
//
//  Architecture:
//   - Single mpv handle for app lifetime.
//   - Render context (OpenGL) bridges mpv's video output to a
//     CAOpenGLLayer that hosts in our SwiftUI view.
//   - Playlist queueing via `loadfile X append` so mpv treats the
//     whole block as one continuous queue (gapless transitions).
//   - Slice timing via per-load `start` and `end` options +
//     keep-open=no so mpv naturally advances when end-time hit.
//   - gapless-audio + prefetch-playlist for seamless inter-item
//     transitions on local + SMB media.
//
//  Event loop:
//   - mpv_set_wakeup_callback fires whenever there are events to
//     drain. We dispatch to MainActor and call mpv_wait_event(0)
//     in a loop until the queue empties, dispatching each event.
//   - We care about: MPV_EVENT_FILE_LOADED, MPV_EVENT_END_FILE,
//     MPV_EVENT_PLAYBACK_RESTART, property changes on `playlist-pos`.
//

import Foundation
#if os(macOS)
import AppKit
import OpenGL.GL
import OpenGL.GL3
#endif

/// One unit of work: file path + slice bounds. Same shape we've used
/// across all engine attempts so PlaybackController doesn't change.
struct PlaybackEntry: Sendable {
    let url: URL
    let startSeconds: Double
    let endSeconds: Double
    /// Squeezed end credits (2026-10-06): the file second the credits
    /// roll, the plan path, and whether this entry is a programme
    /// (feature / carryover) rather than a commercial or bump.
    var creditsAt: Double? = nil
    var planPath: String = ""
    var isShow: Bool = false
    /// A slice of the channel's looping Station ID (the gap filler swapped
    /// at play time): the "Coming up next" corner shows over it.
    var isStationID: Bool = false
    /// Optional explicit cover-art URL passed to mpv as cover-art-file.
    /// Used for HTTP-mode music tracks where mpv can't browse the
    /// streaming dir for a sibling cover.jpg — we hand it the
    /// runtime/music_art URL directly. Defaults nil for normal video.
    var coverArtURL: URL? = nil
    /// Optional preferred audio language (ISO-639, e.g. "eng") for
    /// multi-audio files. Passed to mpv as a per-file `alang=` loadfile
    /// option so the show's chosen track is selected regardless of
    /// which track carries the file's 'default' flag. nil = file default.
    var audioLang: String? = nil
    /// A song's level in dB (PlanItem.gain_db), as this file's own `af`.
    var gainDB: Double? = nil
}

/// Render-context bridge function called from mpv's video thread when
/// a frame is ready. We just signal the view to redraw — the actual
/// render call happens on the main thread inside the view's draw().
///
/// Must be a C-style function pointer (no captures), so we trampoline
/// via the `ctx` opaque pointer back into VideoPlayer.shared.

// Dedup state for the render-update callback. Without this, every
// render-ready signal from mpv (often dozens per second under load)
// dispatches a fresh DispatchQueue.main.async block. If the main
// thread blocks for any reason, those queue up — when it unblocks
// we flood the runloop with hundreds of identical "set needsDisplay
// = true" blocks, causing visible UI hitching. Coalescing means
// only one block is queued at a time; subsequent callbacks are
// silent until that block runs.
private let _renderUpdateLock = NSLock()
private var _renderUpdatePending = false

private func mpvRenderUpdateCallback(ctx: UnsafeMutableRawPointer?) {
    var shouldDispatch = false
    _renderUpdateLock.lock()
    if !_renderUpdatePending {
        _renderUpdatePending = true
        shouldDispatch = true
    }
    _renderUpdateLock.unlock()
    if shouldDispatch {
        DispatchQueue.main.async {
            _renderUpdateLock.lock()
            _renderUpdatePending = false
            _renderUpdateLock.unlock()
            #if os(macOS)
            VideoPlayer.shared.renderView?.needsDisplay = true
            #endif
        }
    }
}

/// Wakeup callback for mpv events. mpv calls this from one of its
/// internal threads when there are events to drain. We hop to main
/// and pump the event queue.
private func mpvWakeupCallback(ctx: UnsafeMutableRawPointer?) {
    DispatchQueue.main.async {
        VideoPlayer.shared.drainEvents()
    }
}

/// `get_proc_address` callback for mpv's OpenGL setup. mpv calls this
/// to look up GL function pointers. RTLD_DEFAULT searches all loaded
/// libraries, which on macOS picks up the OpenGL.framework symbols
/// without needing a specific bundle identifier (more robust than
/// CFBundleGetBundleWithIdentifier which can return nil on some
/// macOS versions).
private func mpvGetProcAddress(ctx: UnsafeMutableRawPointer?, name: UnsafePointer<CChar>?) -> UnsafeMutableRawPointer? {
    guard let name else { return nil }
    return dlsym(UnsafeMutableRawPointer(bitPattern: -2), name)
}

@MainActor
final class VideoPlayer: NSObject {
    static let shared = VideoPlayer()

    /// libmpv core handle. nil until init succeeds.
    private var mpv: OpaquePointer?
    /// Render context for hooking mpv's video output to OpenGL.
    fileprivate var renderContext: OpaquePointer?

    #if os(macOS)
    /// The view mpv renders into. Set by PlayerView when it creates
    /// its NSOpenGLView (PlayerNSView). Weak so the view's lifecycle
    /// stays in SwiftUI's hands.
    fileprivate weak var renderView: PlayerNSView?
    #endif

    // MARK: - Playlist state (mirrors prior engines for consistency)

    private var currentEntries: [PlaybackEntry] = []
    private var currentListSize: Int = 0
    private var currentListIndex: Int = 0
    private var firstItemIndexForLoad: Int = -1
    private var firstItemResumeOffset: Double = 0
    /// Set by loadBlock when the first item starts mid-file: once its
    /// first frame is up, check it landed at the resume offset.
    private var resumeCheckPending = false

    private var onItemChanged: ((Int) -> Void)?
    private var onListEnd: (() -> Void)?
    private var listEndFired: Bool = false
    /// Whether an idle event belongs to the current list (see
    /// ListEndGate in PlaybackRules.swift): the stop of the previous
    /// list can reach us as an idle after loadBlock installed the new
    /// onListEnd.
    private var listEndGate = ListEndGate()

    /// User's sticky subtitle preference within the current channel.
    /// Subtitles default OFF on tune-in (init options `sid=no` +
    /// `sub-auto=no`) — mpv re-applies those defaults on every
    /// loadfile. So when the user hits the CC toggle mid-show, the
    /// next clip (commercial, bumper, next episode in a stack) would
    /// load with subs off again. We mirror the user's choice here
    /// and re-assert `sid` to the first sub track on every
    /// MPV_EVENT_FILE_LOADED while this is true. Reset to false on
    /// channel change (in playLineup) so a fresh tune starts default-
    /// off as designed.
    private var userPrefersSubtitlesOn: Bool = false

    /// True once the viewer manually cycled subtitles on this channel.
    /// Suppresses the per-show auto-on (so a deliberate off / different
    /// language isn't clobbered by the next clip's slang= option) and
    /// makes the FILE_LOADED handler re-assert the user's chosen track.
    /// Reset on channel change.
    private var subUserTouched: Bool = false
    /// The language the viewer cycled to (nil = off), remembered across
    /// clip transitions so the same-language track is reselected.
    private var stickySubLang: String? = nil

    /// Bumped on every loadBlock; passed to appendEntries so stale
    /// prefetches from a prior tune detect they're obsolete and bail.
    private var loadGeneration: Int = 0
    var currentGeneration: Int { loadGeneration }

    /// De-dup guard for scheduled-clip sidecar discovery: the
    /// (path, generation) we last kicked a /media/subs fetch for, so
    /// a double FILE_LOADED doesn't double sub-add the same clip.
    private var lastSidecarClipPath: String?
    private var lastSidecarClipGen: Int = -1

    private override init() {
        super.init()
        setupMpv()
    }

    deinit {
        if let renderContext {
            mpv_render_context_free(renderContext)
        }
        if let handle = mpv {
            mpv_terminate_destroy(handle)
        }
    }

    // MARK: - mpv init

    // Where the platforms differ. The Mac as it always was. tvOS / iOS
    // (the Apple TV app, tried on a real Apple TV 2026-12-06): audio
    // through AudioUnit (mpv's AVFoundation output is Mac-only there);
    // VideoToolbox frames copied into memory, since handing them straight
    // to OpenGL ES showed only green and purple; no terminal.
    #if os(macOS)
    private static let platformAudioOutput = "avfoundation,coreaudio"
    private static let platformHwdec = "videotoolbox"
    private static let platformTerminal = "yes"
    private static let platformAudioExclusive = "no"
    #else
    private static let platformAudioExclusive = "yes"
    /// `-engineAudio null` (a launch argument) plays no sound: testing in
    /// the simulator stays silent, as KVPlayerView's.
    private static let platformAudioOutput = UserDefaults.standard.string(forKey: "engineAudio") ?? "audiounit"
    private static let platformHwdec = "videotoolbox-copy"
    private static let platformTerminal = "no"
    #endif

    private func setupMpv() {
        guard let handle = mpv_create() else {
            NSLog("[VideoPlayer] mpv_create() failed")
            return
        }
        self.mpv = handle

        // Options BEFORE mpv_initialize. These are the IINA-style
        // gapless-playback configuration tuned for our slice model.
        var options: [String: String] = [
            // Video output: render via libmpv into an OpenGL FBO that we control.
            "vo": "libmpv",
            // Audio through AVFoundation, never mpv's coreaudio AO
            // (2026-11-24: a Mac player crashed when the TV was turned
            // off or on, and the sound sometimes cut in and out until a
            // reboot). mpv 0.41's coreaudio AO fails on this Mac at every
            // init ("unable to set the input channel layout", -50) and
            // mpv falls back to avfoundation, which then plays all audio
            // anyway. But the failed init has already registered a
            // CoreAudio device listener and never removes it, so the
            // freed AO stays subscribed. One more leaked listener per
            // file, all day. A TV power change makes the HDMI audio
            // device come and go, the listeners fire into freed memory
            // (crash in hotplug_cb → mp_msg, or a scribble on the live
            // AO's state). Asking for avfoundation first means coreaudio
            // never initialises, so no listener is ever left behind; it
            // stays as the fallback.
            "ao": Self.platformAudioOutput,
            // iPhone and Apple TV: the sound is the app's own, not mixed
            // with other apps' (audiounit asks for MixWithOthers without
            // it, and an app that mixes is never the Now Playing app:
            // CarPlay and the lock screen passed it by). 2026-12-09.
            "audio-exclusive": Self.platformAudioExclusive,
            // CRITICAL: keep-open=no makes mpv advance to next playlist
            // entry when the current one ends (or hits end-time). With
            // keep-open=yes (the default in some configs), mpv pauses at
            // end — which is the bug we hit in our subprocess attempt.
            "keep-open": "no",
            // Gapless audio keeps the audio device open across track
            // transitions. Without this, every transition has a brief
            // silence + audible click as the audio device reinitializes.
            "gapless-audio": "yes",
            // Pre-load the next playlist entry while current one plays.
            // Eliminates the load-time gap at item boundaries.
            "prefetch-playlist": "yes",
            // Cache + readahead settings tuned for SMB throughput.
            "cache": "yes",
            "demuxer-max-bytes": "150MiB",
            "demuxer-readahead-secs": "30",
            // Suppress mpv's input handling — we drive everything from
            // Swift; mpv shouldn't react to keys/mouse on its own.
            "input-default-bindings": "no",
            "input-vo-keyboard": "no",
            "input-cursor": "no",
            // (No "osc": mpv's on-screen controller is a Lua script and
            // the bundled engine has no Lua, so the option doesn't exist.)
            "osd-level": "0",
            // Render embedded cover art as video when playing audio-only
            // files — music channels depend on this for the art display.
            // "attached-picture" tells mpv to decode the ID3/MP4 APIC/covr
            // picture (or FLAC .pictures block) into a video track
            // automatically. No effect on video files.
            // (Was "attachment" until 2026-04-26 — invalid mpv value;
            // logged "failed to set option" silently on every launch.
            // NFS mode worked anyway because mpv's default sibling-file
            // browse found cover.jpg; HTTP mode doesn't have that
            // fallback so the bug finally surfaced.)
            "audio-display": "embedded-first",
            "cursor-autohide": "always",
            // 2026-06-10: dropped to warn. The "temporary" 2026-05-02
            // stream/demux verbosity shipped for a month — on a box
            // playing video 24/7 it wrote verbose log lines
            // continuously (disk growth — LogCapture only rotated at
            // launch back then) and re-emitted each via main-thread NSLog.
            "msg-level": "all=warn",
            // Force terminal output so log messages reach our captured
            // stderr. Without this, mpv (when libmpv) prints nothing
            // to stderr by default — making "why did it end-file?"
            // debugging impossible.
            "terminal": Self.platformTerminal,
            // Hardware decode where possible (VideoToolbox, Apple Silicon and Intel).
            "hwdec": Self.platformHwdec,
            // Cap volume range at 100% (mpv defaults to 130 for software
            // boost, but Remote and most users expect 0-100 as the full
            // range). With this, "+5 from 100" stays at 100, no boost.
            "volume-max": "100",
            // Force precise (frame-accurate) seeking for ALL seek
            // operations — including the implicit start= seek that
            // loadfile applies. Default seeks land on nearest keyframe
            // which over HTTP can intermittently miss the requested
            // position by 5-30 seconds AND occasionally — under
            // race conditions or specific Matroska header layouts —
            // miss it ENTIRELY (mpv plays from frame 0 with the slice
            // start= silently dropped). hr-seek=yes makes the seek
            // exact-position with byte-precise Range requests, which
            // the master supports. Documented intermittent symptom
            // ("Golden Girls played from frame 0 when scheduled
            // mid-show"); see docs/upstream/BUG-block-boundary-tune-in.md
            // for the schedule-side parallel.
            "hr-seek": "yes",
            // Subtitles default OFF. mpv normally auto-selects a sub
            // track on file load when the source flags one as default
            // (Blu-ray rips, anime, many PPV titles do this) — which
            // made the on-TV experience pop subtitles every time a
            // viewer tuned to a channel with such content. Both `sid`
            // (no track selected on file load) and `sub-auto` (don't
            // auto-load external sidecars) lock the default. The
            // toggleSubtitles() path below still flips them on within
            // a channel; channel change resets to off because mpv
            // re-applies these defaults on every loadfile. Linux Qt
            // player got the same change 2026-05-12 (`ba24f73` in the
            // krevon repo); see backlog/linux_player_parity.md (e).
            "sid": "no",
            "sub-auto": "no",
        ]

        #if targetEnvironment(simulator)
        // The simulator draws OpenGL on the CPU: mpv's full-quality
        // scalers there take the main thread whole and the app freezes
        // during an episode. The cheap ones keep it usable for testing.
        options["profile"] = "fast"
        #endif
        for (key, value) in options {
            let result = mpv_set_option_string(handle, key, value)
            if result < 0 {
                NSLog("%@", "[VideoPlayer] failed to set option \(key)=\(value): \(mpvErrorString(result))")
            }
        }

        // HTTP-mode auth header is applied AFTER mpv_initialize
        // below — the property API requires init complete first.

        // Wakeup callback for events.
        mpv_set_wakeup_callback(handle, mpvWakeupCallback, nil)

        let initResult = mpv_initialize(handle)
        guard initResult >= 0 else {
            NSLog("%@", "[VideoPlayer] mpv_initialize failed: \(mpvErrorString(initResult))")
            return
        }

        #if os(iOS)
        // Each file, as it is about to be opened, is asked for at the
        // address the server answers at now (handleEvent, MPV_EVENT_HOOK):
        // a phone's queue is made of addresses, and one made on the home
        // Wi-Fi was all asked for at the home address after the phone had
        // left it (in the car, 2026-12-16: every song sat at 0:00, the
        // server never saw one of them asked for).
        mpv_hook_add(handle, 0, "on_load", 50)
        #endif

        // Observe playlist-pos so we know when mpv advances to a new entry.
        mpv_observe_property(handle, 0, "playlist-pos", MPV_FORMAT_INT64)

        // Subscribe to mpv's internal log messages and route them
        // through MPV_EVENT_LOG_MESSAGE → our event loop → NSLog.
        // CRITICAL for libmpv-embedded usage: the `terminal=yes` /
        // msg-level options control mpv's CLI output, which a libmpv
        // embedder NEVER sees. Without this subscription mpv runs
        // silently — even errors like "failed to open" don't surface.
        // Only warn-and-up is forwarded to NSLog, so that is all we
        // ask mpv for.
        mpv_request_log_messages(handle, "warn")

        NSLog("[VideoPlayer] mpv initialized")

        // One-shot diagnostic: query protocol-list so we can see which
        // stream protocols this libmpv build actually registered at
        // runtime. Helps debug "no protocol handler found" errors that
        // would otherwise be invisible.
        if let cstr = mpv_get_property_string(handle, "protocol-list") {
            let list = String(cString: cstr)
            mpv_free(UnsafeMutableRawPointer(mutating: cstr))
            NSLog("[VideoPlayer] mpv runtime protocols: %@", list)
        }

        // HTTP-mode auth header. Set NOW (post-init) so master-direct
        // streaming works on the first play. The same method is also
        // called from AppDelegate's post-setup hook so a true fresh
        // install (where the secret arrives later via the wizard)
        // updates the running mpv without requiring an app restart.
        applyHTTPAuthHeader()

        // Loudness leveling: apply the house default at init so the very
        // first play is leveled, then MasterSync corrects it to master's
        // authoritative on/off + LUFS target on the next sync. Default
        // matches the broadcaster + Linux players (-24 LUFS, on).
        applyLoudnessFilter(enabled: true, targetLufs: -24)
    }

    /// Apply (or clear) the libmpv `af` audio-filter chain for house-wide
    /// loudness leveling. Mirrors the Live TV broadcaster + the Linux Qt
    /// players so suddenly-loud commercials get pulled down to program
    /// level on every screen. `af` is a global mpv property that persists
    /// across loadfiles (unlike the per-file sid/sub defaults), so one
    /// set holds for every channel change. Called post-init with the
    /// house default and again after each MasterSync with the
    /// authoritative values. Pass enabled=false to clear the filter.
    ///
    /// `masterAF` is master's finished filter (/player/audio-config `af`);
    /// it wins when present. Without it (an older master), the house
    /// compressor + limiter is built here — the same chain as
    /// krevon/audio_leveling.py. loudnorm (before 2026-10-01) measured
    /// over ~3 s and restarted at audio-format changes, so a loud ad
    /// blared for about half a second before it leveled; the
    /// compressor acts in 10 ms, the limiter in 5 ms.
    /// The house leveling mpv runs ("lavfi=[...]" or ""): kept to tell when
    /// a sync brings a different one.
    private var houseAF = ""
    private var houseApplied = false

    /// A measured song's level: mpv's `af` for that file alone, in place of
    /// the house leveling: `gain` dB louder (below 0, quieter), then the
    /// limiter, for the quiet songs that are turned up. The house leveling
    /// is a compressor made for a TV's ads and shows: on a song it squeezed
    /// the music and took about 3 dB off it (2026-12-14; until then a
    /// song's volume went ahead of it). The same as the server's
    /// music_loudness.af_option.
    private static func songFilter(_ gain: Double, eq: Bool = false) -> String {
        String(format: "lavfi=[volume=%.1fdB%@,alimiter=limit=0.84:attack=5:release=50:level=disabled]",
               gain, eq ? MusicEQ.chain() : "")
    }

    /// That filter as a loadfile option; %n% quotes the value (it holds
    /// commas). nil for a song not measured yet: the house leveling, as
    /// everything else.
    static func gainOption(_ gain: Double?, eq: Bool = false) -> String? {
        guard let gain else { return nil }
        let value = songFilter(gain, eq: eq)
        return "af=%\(value.utf8.count)%\(value)"
    }

    /// A song on the phone plays over the server's level (-16 LUFS), at
    /// the level the other music apps play at. Two levels, this device's
    /// choice (Settings, Playback: Music level), as they have: Normal, 2
    /// dB over the server's (-14 LUFS: in a car, the same song at one
    /// stereo setting matched the other app at its Normal), and Loud, 3 dB
    /// over that (-11), where quiet records lean on the limiter.
    static let phoneLoudKey = "krevon.music.loud"
    static var phoneLoud: Bool { UserDefaults.standard.bool(forKey: phoneLoudKey) }
    static var phoneSongLift: Double { phoneLoud ? 5.0 : 2.0 }

    /// The phone's level was changed while a song plays: that song at the
    /// new level at once (its own filter, for this file: the engine puts
    /// the house's back when it ends, as after any song).
    func musicRelevelPlaying(gain: Double?) {
        guard let mpv, let gain else { return }
        let r = mpv_set_property_string(mpv, "af", Self.songFilter(gain + Self.phoneSongLift, eq: true))
        if r < 0 { NSLog("%@", "[VideoPlayer] the song's level was not changed: \(mpvErrorString(r))") }
    }

    /// The address a song still in the queue plays from.
    func musicURL(entryID: Int64) -> String? {
        guard let i = playlistIDs().firstIndex(of: Int(entryID)) else { return nil }
        return getStringProperty("playlist/\(i)/filename")
    }

    /// A song's level for this screen: the phone's (sound only), or a TV's.
    private func songOption(_ gain: Double?, phone: Bool) -> String? {
        Self.gainOption(phone ? gain.map { $0 + Self.phoneSongLift } : gain, eq: phone)
    }

    func applyLoudnessFilter(enabled: Bool, targetLufs: Int, masterAF: String? = nil) {
        guard let mpv else { return }
        let fallback = "lavfi=[acompressor=threshold=\(targetLufs - 2)dB:ratio=4:attack=10:"
            + "release=300:makeup=2,alimiter=limit=0.84:attack=5:release=50:level=disabled]"
        let given = masterAF?.trimmingCharacters(in: .whitespaces) ?? ""
        let af = enabled ? (given.isEmpty ? fallback : given) : ""
        // Unchanged (every sync says it again): left alone. Set again, it
        // took the place of the level of the song playing (a song's level
        // is its own filter), for the rest of that song.
        if houseApplied, af == houseAF { return }
        houseApplied = true
        houseAF = af
        let r = mpv_set_property_string(mpv, "af", af)
        if r < 0 {
            NSLog("%@", "[VideoPlayer] failed to set af=\(af): \(mpvErrorString(r))")
        } else {
            NSLog("%@", "[VideoPlayer] loudness af \(enabled ? "applied: \(af)" : "cleared")")
        }
    }

    /// Apply the current cached media auth secret to mpv's
    /// `http-header-fields` property. Called both at init and
    /// after the first-run wizard saves (which fetches the
    /// secret from master and writes it to settings). mpv reads
    /// the property on each subsequent load so an update here
    /// takes effect on the very next URL handed to mpv.
    func applyHTTPAuthHeader() {
        guard let mpv else { return }
        // An outside stream is playing: the key goes on again with
        // setMediaAuth(true) at the next channel.
        guard mediaAuthOn else { return }
        let s = SettingsStore.shared.current
        guard !s.cachedMediaSecret.isEmpty else {
            NSLog("[VideoPlayer] skipping http-header-fields update (secret empty)")
            return
        }
        let header = "X-Krevon-Media-Auth: \(s.cachedMediaSecret)"
        let r = mpv_set_property_string(mpv, "http-header-fields", header)
        if r < 0 {
            NSLog("%@", "[VideoPlayer] failed to set http-header-fields: \(mpvErrorString(r))")
        } else {
            NSLog("%@", "[VideoPlayer] mpv http-header-fields applied (\(s.cachedMediaSecret.count)-char secret)")
        }
    }

    /// Send the household's media key with mpv's HTTP requests (the
    /// server's own streams) or not: a streaming channel's outside hosts
    /// got it too, as a header on every request (release review
    /// 2026-12-04). Set per channel by PlaybackController.
    private(set) var mediaAuthOn = true

    func setMediaAuth(_ on: Bool) {
        guard on != mediaAuthOn else { return }
        mediaAuthOn = on
        if on {
            applyHTTPAuthHeader()
        } else if let mpv {
            let r = mpv_set_property_string(mpv, "http-header-fields", "")
            if r < 0 {
                NSLog("%@", "[VideoPlayer] could not clear http-header-fields: \(mpvErrorString(r))")
            }
        }
    }

    /// The generation the off-air sequence was loaded in: while nothing
    /// else has loaded since, the channel is showing Goodnight/Off-air.
    private var offAirGeneration: Int? = nil
    var isOffAirSequence: Bool { offAirGeneration == loadGeneration }

    #if os(macOS)
    // MARK: - Render context setup (called from PlayerView when its
    // OpenGL view is ready)

    func attachRenderContext(to view: PlayerNSView) {
        guard let mpv else { return }
        guard renderContext == nil else {
            // Already set up; just update which view receives redraw signals.
            self.renderView = view
            return
        }
        self.renderView = view

        // CRITICAL: mpv_render_context_create needs the OpenGL context
        // to be CURRENT on this thread when called. Without this, mpv
        // can't resolve GL function pointers and returns "not supported".
        guard let glContext = view.openGLContext else {
            NSLog("[VideoPlayer] attach: view has no OpenGL context yet")
            return
        }
        glContext.makeCurrentContext()
        defer { NSOpenGLContext.clearCurrentContext() }

        let apiTypeStr = strdup("opengl")
        defer { free(apiTypeStr) }

        // Pointer-stability dance: `initParams` and `apiTypeStr` need to
        // outlive the call to mpv_render_context_create AND the pointers
        // we hand to it via the params array need to be the actual
        // addresses of those values. Nest withUnsafeMutablePointer to
        // keep the addresses stable through the call.
        var initParams = mpv_opengl_init_params(
            get_proc_address: mpvGetProcAddress,
            get_proc_address_ctx: nil
        )

        let result = withUnsafeMutablePointer(to: &initParams) { initPtr -> Int32 in
            var params: [mpv_render_param] = [
                mpv_render_param(type: MPV_RENDER_PARAM_API_TYPE,
                                 data: UnsafeMutableRawPointer(apiTypeStr)),
                mpv_render_param(type: MPV_RENDER_PARAM_OPENGL_INIT_PARAMS,
                                 data: UnsafeMutableRawPointer(initPtr)),
                mpv_render_param(type: MPV_RENDER_PARAM_INVALID, data: nil),
            ]
            return params.withUnsafeMutableBufferPointer { buf -> Int32 in
                var ctx: OpaquePointer?
                let rc = mpv_render_context_create(&ctx, mpv, buf.baseAddress)
                self.renderContext = ctx
                return rc
            }
        }

        guard result >= 0, let ctx = renderContext else {
            NSLog("%@", "[VideoPlayer] mpv_render_context_create failed: \(mpvErrorString(result))")
            return
        }

        // Wire the redraw callback so mpv can ask us to render new frames.
        mpv_render_context_set_update_callback(ctx, mpvRenderUpdateCallback, nil)

        NSLog("[VideoPlayer] mpv render context attached")
    }

    /// Called from PlayerNSView.draw() to actually render the current
    /// mpv frame into the view's OpenGL framebuffer. Same pointer-
    /// stability dance as attachRenderContext: the addresses we pass
    /// in the params array need to outlive mpv's read of them.
    func renderFrame(width: Int32, height: Int32) {
        guard let ctx = renderContext else { return }

        var fbo = mpv_opengl_fbo(fbo: 0, w: width, h: height, internal_format: 0)
        var flipY: CInt = 1   // OpenGL framebuffer Y is flipped vs mpv's default

        withUnsafeMutablePointer(to: &fbo) { fboPtr in
            withUnsafeMutablePointer(to: &flipY) { flipPtr in
                var params: [mpv_render_param] = [
                    mpv_render_param(type: MPV_RENDER_PARAM_OPENGL_FBO,
                                     data: UnsafeMutableRawPointer(fboPtr)),
                    mpv_render_param(type: MPV_RENDER_PARAM_FLIP_Y,
                                     data: UnsafeMutableRawPointer(flipPtr)),
                    mpv_render_param(type: MPV_RENDER_PARAM_INVALID, data: nil),
                ]
                params.withUnsafeMutableBufferPointer { buf in
                    _ = mpv_render_context_render(ctx, buf.baseAddress)
                }
            }
        }
    }
    #else
    /// The mpv handle, for the drawing surface (the Apple TV / iPhone
    /// app's KVRenderView, which makes its own OpenGL ES render context
    /// on it). The Mac attaches its OpenGL view above instead.
    var handle: OpaquePointer? { mpv }
    #endif

    // MARK: - Public API (matches prior engines for PlaybackController)

    func loadBlock(
        entries: [PlaybackEntry],
        firstIndex: Int,
        resumeOffset: Double,
        keepSubtitleChoice: Bool = false,
        onItemChanged: @escaping (Int) -> Void,
        onListEnd: @escaping () -> Void
    ) {
        guard mpv != nil else { return }   // body uses sendCommand which re-checks
        guard !entries.isEmpty else {
            NSLog("[VideoPlayer] loadBlock called with empty entries — nothing to play")
            return
        }

        // Bump generation so any in-flight stale appendEntries discards.
        loadGeneration += 1

        self.currentEntries = entries
        self.currentListSize = entries.count
        self.currentListIndex = max(0, min(firstIndex, entries.count - 1))
        self.firstItemIndexForLoad = self.currentListIndex
        self.firstItemResumeOffset = resumeOffset
        self.onItemChanged = onItemChanged
        self.onListEnd = onListEnd
        self.listEndFired = false

        // Stop & clear current playlist.
        sendCommand(["stop"])
        sendCommand(["playlist-clear"])
        // Channel change resets the sticky-subs preference. Default
        // is subtitles OFF (per the init options), UNLESS the viewer
        // opted into "Subtitles default on" in on-TV Settings →
        // Playback (M3d). Either way the CC button still toggles
        // within a channel and the file-loaded callback keeps the
        // chosen state across clip transitions.
        // …except when the same channel is re-loading itself at a block
        // boundary (keepSubtitleChoice): subtitles someone turned on
        // must not switch off mid-evening.
        if !keepSubtitleChoice {
            userPrefersSubtitlesOn = SettingsStore.shared.current.subtitlesDefaultOn
            // Channel change also forgets any manual subtitle-cycle choice
            // so a fresh tune re-applies the per-show / global default.
            subUserTouched = false
            stickySubLang = nil
        }
        // Clear any pause state lingering from a previous load (e.g. a
        // block-boundary hold, or the user's own pause) so the new
        // playlist never loads and freezes on its first frame. Always
        // force pause=no here so a tune is never inherited from a
        // previous mode.
        sendCommand(["set", "pause", "no"])

        // Queue items from firstIndex onward via loadfile append.
        // First item gets resumeOffset as its start; rest use their
        // own slice start.
        for idx in self.currentListIndex..<entries.count {
            let entry = entries[idx]
            let start = (idx == firstIndex && resumeOffset > 0) ? resumeOffset : entry.startSeconds
            queueEntry(entry, startOverride: start, mode: idx == firstIndex ? "replace" : "append")
        }

        // Defensive seek: the loadfile `start=` option is intermittently
        // dropped by mpv (specific Matroska headers? race against
        // the demuxer's Range probe?). Symptom: scheduled mid-show
        // tune plays from frame 0 instead of the resume offset.
        // The check runs at the first frame (PLAYBACK_RESTART): a seek
        // sent right after loadfile reached mpv before the file was
        // open and was refused every time ("mpv_command seek failed",
        // on every tune — Mac player log 2026-10-04).
        resumeCheckPending = resumeOffset > 0

        // The playlist now holds only this list (cleared above), so its
        // first entry's id marks where this list's files begin.
        listEndGate.begin(firstEntryId: getIntProperty("playlist/0/id").map { Int64($0) })

        NSLog("%@", "[VideoPlayer] loadBlock count=\(entries.count) firstIndex=\(self.currentListIndex) resume=\(resumeOffset) gen=\(loadGeneration)")
        onItemChanged(self.currentListIndex)
    }

    func appendEntries(_ entries: [PlaybackEntry], forGeneration generation: Int) {
        guard !entries.isEmpty else { return }
        guard generation == loadGeneration else {
            NSLog("%@", "[VideoPlayer] appendEntries STALE (gen=\(generation), current=\(loadGeneration)) — discarding \(entries.count) items from prior channel")
            return
        }
        currentEntries.append(contentsOf: entries)
        currentListSize += entries.count
        listEndFired = false
        for entry in entries {
            queueEntry(entry, startOverride: entry.startSeconds, mode: "append")
        }
        NSLog("%@", "[VideoPlayer] appendEntries +\(entries.count), playlist now \(currentListSize) items")
    }

    func stop() {
        // A stop starts a new generation too: callbacks and waits of the
        // playlist it ends must see that it is gone (release review
        // 2026-12-04; PlaybackController counted on it already).
        loadGeneration += 1
        sendCommand(["stop"])
        sendCommand(["playlist-clear"])
        // Reset playlist-loop + single-file loop so a subsequent
        // standard-channel tune doesn't inherit a shuffle channel's
        // loop=inf OR the off-air fallback's loop-file=inf settings.
        sendCommand(["set", "loop-playlist", "no"])
        sendCommand(["set", "loop-file", "no"])
        currentEntries = []
        currentListSize = 0
        currentListIndex = 0
        onItemChanged = nil
        onListEnd = nil
        listEndFired = false
    }

    /// Play the broadcast-tradition "sign-off cinematic then loop the
    /// test pattern" sequence used as the default rendering for any
    /// off-air block (`event=signoff`, `event=offair`, or a scheduling
    /// gap that the V2 generator persists as a LiquidOffAirBlock with
    /// empty plan_json).
    ///
    /// Mac parity for the Linux player's `_tune_offair_fallback`
    /// shipped 2026-05-13.
    ///
    /// The pattern is queued once behind the sign-off, looping as its
    /// own file option (loop-file=inf), so mpv goes straight from the
    /// Goodnight's last frame into the loop and keeps it up however long
    /// the channel is off. It used to be 200 copies of the three-minute
    /// loop: after ten hours mpv went idle and the screen went black
    /// (release review 2026-12-04).
    ///
    /// If `signOffURL` is nil, the cinematic phase is skipped and the
    /// pattern starts immediately. If `offAirURL` is nil only the
    /// cinematic plays.
    func playOffAirSequence(signOffURL: URL?, offAirURL: URL?) {
        guard mpv != nil else { return }
        guard signOffURL != nil || offAirURL != nil else { return }

        // Bump generation so any in-flight stale rolling-prefetch
        // appendEntries from a prior standard-channel tune discards.
        loadGeneration += 1

        // Reset playlist state — there's no rolling prefetch here.
        currentEntries = []
        currentListSize = 0
        currentListIndex = 0
        firstItemIndexForLoad = 0
        firstItemResumeOffset = 0
        onItemChanged = nil
        onListEnd = nil
        listEndFired = false

        sendCommand(["stop"])
        sendCommand(["playlist-clear"])
        sendCommand(["set", "pause", "no"])
        // Both flags reset — pattern repetition is via playlist
        // length, not loop-file=inf.
        sendCommand(["set", "loop-file", "no"])
        sendCommand(["set", "loop-playlist", "no"])

        var firstItemLoaded = false

        if let signOff = signOffURL {
            let target = signOff.isFileURL ? signOff.path : signOff.absoluteString
            sendCommand(["loadfile", target, "replace"])
            firstItemLoaded = true
            NSLog("%@", "[VideoPlayer] off-air sequence: sign-off=\(target)")
        }

        if let offAir = offAirURL {
            let target = offAir.isFileURL ? offAir.path : offAir.absoluteString
            let mode = firstItemLoaded ? "append" : "replace"
            sendCommand(["loadfile", target, mode, "-1", "loop-file=inf"])
            firstItemLoaded = true
            NSLog("%@", "[VideoPlayer] off-air sequence: pattern=\(target) looping")
        }
        offAirGeneration = loadGeneration
    }

    // MARK: - Command helpers

    /// Build the per-load options string (start=, end=) and issue the
    /// loadfile command. mpv's loadfile signature:
    ///   loadfile <url> [<flags> [<index> [<options>]]]
    /// We use index=-1 (default position) and pass options as a comma-
    /// separated key=value string.
    private func queueEntry(_ entry: PlaybackEntry, startOverride: Double, mode: String) {
        var opts: [String] = []
        if startOverride > 0 {
            opts.append("start=\(startOverride)")
        }
        // Use end for slice end. With keep-open=no (set globally) this
        // makes mpv naturally advance to the next playlist entry when
        // playback hits end_time, instead of pausing.
        if entry.endSeconds > startOverride {
            opts.append("end=\(entry.endSeconds)")
        }
        // HTTP-mode music: pass the cover URL explicitly so mpv shows
        // album art even when the audio file has no embedded picture
        // (sibling cover.jpg can't be auto-discovered over HTTP). Local
        // file URLs work too; mpv treats this as the external cover.
        if let cover = entry.coverArtURL {
            let coverArg = cover.isFileURL ? cover.path : cover.absoluteString
            opts.append("cover-art-file=\(coverArg)")
        }
        // Per-show preferred audio language on multi-audio files. A
        // single ISO code (no commas, which the loadfile options string
        // reserves as its separator) — matches the file's track lang
        // tags, overriding the 'default' disposition (Delicious in
        // Dungeon: English present but Japanese flagged default).
        #if os(iOS)
        // The phone's sound-track menu sets `aid` while a file plays.
        // Naming it here makes it this file's own: mpv puts back what it
        // was when the file ends, so a pick never follows into the next
        // file (whose second track may be another language, or missing:
        // an `aid` the file doesn't have plays no sound at all).
        opts.append("aid=auto")
        #endif
        loadedAudioLang = viewerAudioLang ?? entry.audioLang
        if let lang = loadedAudioLang, !lang.isEmpty {
            opts.append("alang=\(lang)")
        }
        if let g = Self.gainOption(entry.gainDB) { opts.append(g) }
        // (Subtitle auto-on is handled in the FILE_LOADED / sidecar-
        // attach re-apply, not here — Krevon's subs are sidecars added
        // after load, which a baked slang= option wouldn't catch.)

        // isFileURL → local path; else preserve full URL string
        // (see loadLoopingPlaylist for the rationale — URL.path
        // strips scheme+host and breaks remote playback).
        let target = entry.url.isFileURL ? entry.url.path : entry.url.absoluteString
        var args = ["loadfile", target, mode]
        if !opts.isEmpty {
            args.append("-1")  // index slot (default position)
            args.append(opts.joined(separator: ","))
        }
        // Diagnostic for the "tune-in plays from frame 0 instead of seek
        // offset" bug — log the exact mpv command so we can confirm
        // start=/end= options reach mpv on every loadfile. If the bug
        // fires and these logs show start= correctly, the issue is in
        // mpv-side seek (e.g. HTTP Range support); if start= is
        // missing, the issue is in this construction.
        NSLog("[VideoPlayer] mpv loadfile cmd: %@", args.description)
        sendCommand(args)
    }

    // MARK: - Looping playlist playback

    /// Load a list of files as a continuously-looping playlist.
    /// Used for channels which have no schedule (music, loop, off-air
    /// fallback) — they just cycle through their files.
    ///
    /// Differs from loadBlock in two ways:
    /// 1. No slice timing — each file plays full duration, naturally
    ///    advances to next via mpv's keep-open=no
    /// 2. loop-playlist=inf so the queue cycles forever (vs loadBlock
    ///    which expects PlaybackController to append more entries
    ///    via rolling prefetch)
    func loadLoopingPlaylist(entries: [PlaybackEntry]) {
        guard mpv != nil else { return }
        guard !entries.isEmpty else { return }

        // Bump generation so any stale rolling-prefetch appendEntries
        // from a prior standard-channel tune discard themselves.
        loadGeneration += 1

        // Reset playlist tracking (no rolling prefetch here)
        currentEntries = entries
        currentListSize = entries.count
        currentListIndex = 0
        firstItemIndexForLoad = 0
        firstItemResumeOffset = 0
        onItemChanged = nil
        onListEnd = nil
        listEndFired = false

        // Stop current playlist + clear
        sendCommand(["stop"])
        sendCommand(["playlist-clear"])
        // Clear any pause state lingering from a previous load — same
        // rationale as loadBlock above.
        sendCommand(["set", "pause", "no"])

        // CRITICAL: enable infinite playlist loop. Without this, mpv
        // would idle after the last video finishes. With this, mpv
        // wraps back to the first video automatically.
        sendCommand(["set", "loop-playlist", "inf"])

        // Queue all entries via queueEntry (same helper loadBlock uses)
        // so per-file options like cover-art-file (HTTP-mode music)
        // get applied. queueEntry handles isFileURL → path vs
        // absoluteString correctly for local + remote.
        for (idx, entry) in entries.enumerated() {
            let mode = (idx == 0) ? "replace" : "append"
            queueEntry(entry, startOverride: 0, mode: mode)
        }

        NSLog("%@", "[VideoPlayer] loadLoopingPlaylist \(entries.count) entries, loop=inf")
    }

    /// End the playing entry now — the schedule's catch-up when the
    /// channel has fallen behind (PlaybackController). Only if `index`
    /// is still the one playing, in the same load, not paused, and not
    /// the last queued entry (the list end has its own handling).
    @discardableResult
    func endEntryEarly(index: Int, generation: Int) -> Bool {
        guard generation == loadGeneration, index == currentListIndex,
              index < currentListSize - 1,
              getStringProperty("pause") != "yes" else { return false }
        sendCommand(["playlist-next", "force"])
        return true
    }

    /// Set mpv's pause state explicitly. Used by the block-boundary
    /// hold in PlaybackController.
    func setPaused(_ paused: Bool) {
        sendCommand(["set", "pause", paused ? "yes" : "no"])
    }

    /// Pause without waiting for the player to answer. When the car or
    /// the headphones go away the player is busy with its sound output,
    /// and asking it the usual way held the app still until it was done
    /// (4 s as a car's screen came back, the phone's diary, 2026-12-15).
    func pauseWithoutWaiting() {
        guard let mpv else { return }
        var paused: Int32 = 1
        mpv_set_property_async(mpv, 0, "pause", MPV_FORMAT_FLAG, &paused)
    }

    // MARK: - Volume / playback controls

    /// Adjust volume by `delta` (typically ±5). mpv clamps to its
    /// configured volume-max (default 100). Returns the new volume.
    func adjustVolume(by delta: Int) -> Int {
        sendCommand(["add", "volume", "\(delta)"])
        return getIntProperty("volume") ?? 0
    }

    /// Toggle mute. Returns the new mute state.
    func toggleMute() -> Bool {
        sendCommand(["cycle", "mute"])
        return getBoolProperty("mute") ?? false
    }

    /// Set mute explicitly. Idempotent — muting an already-muted
    /// (or unmuting an already-unmuted) sink is a no-op in mpv.
    /// Used by the /player/volume/{up,down} handler so a user's
    /// volume-key press implies "unmute and adjust," matching TV
    /// remote convention.
    func setMute(_ muted: Bool) {
        sendCommand(["set", "mute", muted ? "yes" : "no"])
    }

    /// Read current volume (0-100).
    func currentVolume() -> Int {
        getIntProperty("volume") ?? 0
    }

    /// Read current mute state.
    func currentMuted() -> Bool {
        getBoolProperty("mute") ?? false
    }

    /// Toggle pause/play. Returns the new paused state.
    func togglePause() -> Bool {
        sendCommand(["cycle", "pause"])
        return getBoolProperty("pause") ?? false
    }

    /// True if mpv has a file loaded (not idle). Used by /player/status
    /// to report `playing` instead of always-`stopped`. Doesn't
    /// distinguish play vs pause — that's `currentlyPaused()` below.
    func isLoaded() -> Bool {
        // mpv's `idle-active` is yes when nothing is loaded/playing.
        !(getBoolProperty("idle-active") ?? true)
    }

    /// True if loaded AND paused. Lets the Remote toggle button reflect
    /// state correctly without us needing a separate "paused" route.
    func currentlyPaused() -> Bool {
        getBoolProperty("pause") ?? false
    }

    /// Current playback position in seconds, or nil if no file loaded.
    /// Used by the transport overlay to draw progress fill + elapsed
    /// time text. mpv updates time-pos every frame.
    func currentTimeSeconds() -> Double? {
        getDoubleProperty("time-pos")
    }

    /// Total duration of the loaded file in seconds, or nil if mpv
    /// hasn't determined it yet (very early in load) or if the file
    /// is a live stream with no fixed length.
    func durationSeconds() -> Double? {
        getDoubleProperty("duration")
    }

    // MARK: - On-demand music channel

    /// Replace the playlist with an ordered list of stream URLs and
    /// start at `startIndex`. Audio-only; the WebView stays on top as
    /// the UI. Mirrors the Linux /player/music/play behaviour.
    /// `audioOnly`: the songs play with no picture (vid=no) and their own
    /// clock (video-sync=audio), each per file so the next video is as
    /// before. The phone's Music tab draws its own cover; with a song's
    /// cover as a picture timed to the screen, the sound stopped when the
    /// app went to the background (the picture is not drawn there, so the
    /// engine waited for screen refreshes that never came).
    /// `readAhead`: the engine reads the next song while this one plays
    /// (false on the phone since 2026-12-11: the phone fetches the next
    /// songs itself, into its song cache, and they play from there).
    func playMusicQueue(urls: [String], startIndex: Int, audioOnly: Bool = false, gains: [Double?] = [],
                        readAhead: Bool = true) {
        guard !urls.isEmpty else { return }
        let start = max(0, min(startIndex, urls.count - 1))
        buildingMusicQueue = true
        defer { buildingMusicQueue = false }
        // The next song read whole while this one plays (each is read whole
        // as it starts, so the engine moves on to the next one early): a
        // stretch without signal on the road doesn't stop the music at the
        // song change (2026-12-10, after the music polish review).
        if audioOnly, readAhead {
            musicPrefetch = true
            setStringProperty("prefetch-playlist", "yes")
        }
        sendCommand(["stop"])
        sendCommand(["playlist-clear"])
        sendCommand(["set", "pause", "no"])
        // FIRST entry must be `replace` — that's what actually starts
        // mpv's playback core. `append` alone (then set playlist-pos)
        // leaves mpv idle on libmpv (songs wouldn't play on
        // the Mac). Rest are `append` so prev/next traverse the whole
        // queue; jump to the requested start once playback is live.
        for (i, u) in urls.enumerated() {
            var args = ["loadfile", u, i == 0 ? "replace" : "append"]
            var opts: [String] = []
            // Songs are read in whole as soon as they start (a few MB):
            // a dead spot on the road doesn't stop the one playing.
            if audioOnly { opts.append("vid=no,video-sync=audio,cache=yes,cache-secs=3600,demuxer-readahead-secs=3600") }
            // Each song at one level (its measured gain).
            if i < gains.count, let g = songOption(gains[i], phone: audioOnly) { opts.append(g) }
            if !opts.isEmpty { args += ["-1", opts.joined(separator: ",")] }
            sendCommand(args)
        }
        if start != 0 {
            sendCommand(["set", "playlist-pos", String(start)])
        }
        musicShuffleOn = false  // fresh queue = original order
        // Snapshot {mpv entry id: original index} from the just-built
        // playlist (order == submit order, pre-shuffle). Entry `id`
        // is unique + stable across shuffle AND duplicate URLs (same
        // track twice), so the now-playing slot maps back exactly.
        var ids: [Int: Int] = [:]
        for (i, eid) in playlistIDs().enumerated() where eid >= 0 {
            ids[eid] = i
        }
        musicIDToOrig = ids
    }

    // mpv playlist entry-id → ORIGINAL submit index. mpv's
    // playlist-pos indexes the CURRENT (possibly shuffled) playlist;
    // the UI's queue[] is in submit order. id-based mapping is
    // shuffle- and duplicate-safe (URL-string matching was not).
    private var musicIDToOrig: [Int: Int] = [:]
    /// The engine reads the next song ahead (a music queue is playing).
    private var musicPrefetch = false
    private var buildingMusicQueue = false

    private func musicOrigPos() -> Int {
        let pos = getIntProperty("playlist-pos") ?? -1
        let ids = playlistIDs()
        if ids.indices.contains(pos), let orig = musicIDToOrig[ids[pos]] {
            return orig
        }
        return pos
    }

    // MARK: the queue's entries, kept (2026-12-11)

    /// The playlist's entry ids in order, as last read. Every change to the
    /// playlist goes through `sendCommand` (it bumps `playlistGen`), so the
    /// copy is good until then. Before, the Music tab asked the engine for
    /// each entry, one at a time on the main thread: Coming up asked for 500
    /// on every redraw, and the status poll ~16 times every 0.7 s. While the
    /// engine was busy starting or dropping a song (skipping in the car on
    /// cellular) each ask waited for it, the app stopped answering, and
    /// CarPlay closed it with the music still playing.
    private var playlistGen = 0
    private var idsCache: (gen: Int, ids: [Int])?

    private func playlistIDs() -> [Int] {
        if let c = idsCache, c.gen == playlistGen { return c.ids }
        let count = getIntProperty("playlist-count") ?? 0
        let ids = (0..<max(0, count)).map { getIntProperty("playlist/\($0)/id") ?? -1 }
        idsCache = (playlistGen, ids)
        return ids
    }

    private static let playlistCommands: Set<String> = [
        "loadfile", "loadlist", "playlist-clear", "playlist-move", "playlist-remove",
        "playlist-shuffle", "playlist-unshuffle", "stop",
    ]

    /// The songs after the one playing, in the order they will play
    /// (shuffled or not): each one's place in the queue as given and its
    /// playlist entry id. At most `limit`.
    /// `held`: the entry waited for while the player is stopped (no
    /// position then: the list began at the top of the queue).
    /// `at`: the playlist position as last read (MusicNow's status), so
    /// the engine isn't asked again.
    func musicUpcoming(limit: Int = 200, held: Int64? = nil, at: Int? = nil) -> [(orig: Int, entryID: Int64)] {
        upcoming(ids: playlistIDs(), pos: at ?? getIntProperty("playlist-pos") ?? -1, limit: limit, held: held)
    }

    private func upcoming(ids: [Int], pos: Int, limit: Int, held: Int64?) -> [(orig: Int, entryID: Int64)] {
        var pos = pos
        if pos < 0, let held {
            guard let i = ids.firstIndex(of: Int(held)) else { return [] }
            pos = i
        }
        var out: [(orig: Int, entryID: Int64)] = []
        var i = max(pos + 1, 0)
        while i < ids.count && out.count < limit {
            if let orig = musicIDToOrig[ids[i]] { out.append((orig, Int64(ids[i]))) }
            i += 1
        }
        return out
    }

    func musicNext() { sendCommand(["playlist-next", "weak"]) }

    /// The entry `step` places on in play order from the entry with this id
    /// (nil: from playlist position `at`, as last read), round the ends
    /// when `wrap`: its place in the queue as given, its id and its
    /// playlist position. For a skip shown before the engine is asked
    /// (the phone's Music, 2026-12-11).
    func musicEntry(from entryID: Int64?, at: Int?, step: Int, wrap: Bool) -> (orig: Int, entryID: Int64, index: Int)? {
        let ids = playlistIDs()
        guard !ids.isEmpty else { return nil }
        let start: Int
        if let entryID {
            guard let i = ids.firstIndex(of: Int(entryID)) else { return nil }
            start = i
        } else {
            start = at ?? getIntProperty("playlist-pos") ?? -1
        }
        guard ids.indices.contains(start) else { return nil }
        var to = start + step
        if !ids.indices.contains(to) {
            guard wrap else { return nil }
            to = ((to % ids.count) + ids.count) % ids.count
        }
        guard let orig = musicIDToOrig[ids[to]] else { return nil }
        return (orig, Int64(ids[to]), to)
    }

    /// A song added to the music queue (the phone's Play Next and Add to
    /// Queue, 2026-12-10): appended, then moved to play next when asked;
    /// `orig` is its place in the caller's queue. Its entry id, or nil.
    @discardableResult
    func musicAdd(url: String, orig: Int, gain: Double? = nil, audioOnly: Bool = false, next: Bool = false) -> Int64? {
        var opts: [String] = []
        if audioOnly { opts.append("vid=no,video-sync=audio,cache=yes,cache-secs=3600,demuxer-readahead-secs=3600") }
        if let g = songOption(gain, phone: audioOnly) { opts.append(g) }
        var args = ["loadfile", url, "append"]
        if !opts.isEmpty { args += ["-1", opts.joined(separator: ",")] }
        // The copy kept gets the new entry (one ask), not a read of the whole
        // playlist again: a radio's 25 songs added one after another each
        // read every entry on the main thread.
        var ids = playlistIDs()
        guard sendCommand(args), let eid = getIntProperty("playlist/\(ids.count)/id") else { return nil }
        ids.append(eid)
        idsCache = (playlistGen, ids)
        let count = ids.count
        musicIDToOrig[eid] = orig
        let pos = getIntProperty("playlist-pos") ?? -1
        if next, pos >= 0, pos + 1 < count - 1,
           sendCommand(["playlist-move", String(count - 1), String(pos + 1)]) {
            ids.removeLast()
            ids.insert(eid, at: pos + 1)
            idsCache = (playlistGen, ids)
        }
        return Int64(eid)
    }

    /// A song still to come swapped for the same song at another address
    /// (the phone's copy of it, fetched meanwhile): the new entry takes the
    /// old one's place and its place in the queue as given. Its entry id;
    /// nil when it is the one playing, already played, or not there.
    func musicReplace(entryID: Int64, url: String, gain: Double? = nil, audioOnly: Bool = false) -> Int64? {
        var ids = playlistIDs()
        let pos = getIntProperty("playlist-pos") ?? -1
        guard let i = ids.firstIndex(of: Int(entryID)), i > pos, let orig = musicIDToOrig[Int(entryID)] else { return nil }
        var opts: [String] = []
        if audioOnly { opts.append("vid=no,video-sync=audio,cache=yes,cache-secs=3600,demuxer-readahead-secs=3600") }
        if let g = songOption(gain, phone: audioOnly) { opts.append(g) }
        var args = ["loadfile", url, "append"]
        if !opts.isEmpty { args += ["-1", opts.joined(separator: ",")] }
        guard sendCommand(args), let eid = getIntProperty("playlist/\(ids.count)/id") else { return nil }
        ids.append(eid)
        idsCache = (playlistGen, ids)
        // To the old one's place (it moves down one), then the old one out.
        guard sendCommand(["playlist-move", String(ids.count - 1), String(i)]) else {
            if sendCommand(["playlist-remove", String(ids.count - 1)]) { ids.removeLast() }
            idsCache = (playlistGen, ids)
            return nil
        }
        ids.removeLast()
        ids.insert(eid, at: i)
        musicIDToOrig[eid] = orig
        if sendCommand(["playlist-remove", String(i + 1)]) {
            ids.remove(at: i + 1)
            musicIDToOrig[Int(entryID)] = nil
        }
        idsCache = (playlistGen, ids)
        return Int64(eid)
    }

    /// The song before the one playing, in play order: its place in the
    /// queue as given (the phone's Coming up shows it dimmed).
    func musicBefore() -> Int? {
        let pos = getIntProperty("playlist-pos") ?? -1
        let ids = playlistIDs()
        guard pos > 0, ids.indices.contains(pos - 1) else { return nil }
        return musicIDToOrig[ids[pos - 1]]
    }

    /// The phone's Coming up, dragged (2026-12-10): the song with this
    /// entry id moves to play just before `before` (nil: last).
    func musicMove(entryID: Int64, before: Int64?) {
        let ids = playlistIDs()
        let count = ids.count
        func index(_ id: Int64) -> Int? { ids.firstIndex(of: Int(id)) }
        guard let from = index(entryID) else { return }
        let to = before.flatMap(index) ?? count
        guard to != from, to != from + 1 else { return }
        guard sendCommand(["playlist-move", String(from), String(to)]) else { return }
        // The copy kept, moved the same way (mpv puts it before `to`).
        var moved = ids
        let e = moved.remove(at: from)
        moved.insert(e, at: from < to ? to - 1 : to)
        idsCache = (playlistGen, moved)
    }

    /// The phone's Coming up, a song swiped away: out of the queue.
    func musicRemove(entryID: Int64) {
        let pos = getIntProperty("playlist-pos") ?? -1
        var ids = playlistIDs()
        guard let i = ids.firstIndex(of: Int(entryID)), i != pos else { return }
        guard sendCommand(["playlist-remove", String(i)]) else { return }
        // The copy kept, without it (Clear removes them one by one).
        ids.remove(at: i)
        idsCache = (playlistGen, ids)
    }

    /// A song of the music queue couldn't be played (its playlist entry
    /// id). Set by the phone's Music tab while it plays; nil otherwise.
    var onMusicLoadError: ((Int64) -> Void)?

    /// The queue's original position (as given to playMusicQueue) of the
    /// entry with this id.
    func musicOrigIndex(entryID: Int64) -> Int? { musicIDToOrig[Int(entryID)] }

    /// Stop where the queue is, keeping it (waiting for a connection).
    func musicHold() { sendCommand(["stop", "keep-playlist"]) }

    /// Play the queue's entry with this id (or the one after it); false
    /// when the queue has no such entry.
    @discardableResult
    func musicPlay(entryID: Int64, next: Bool = false) -> Bool {
        let ids = playlistIDs()
        guard let i = ids.firstIndex(of: Int(entryID)) else { return false }
        let target = next ? i + 1 : i
        guard target < ids.count else { return false }
        sendCommand(["playlist-play-index", String(target)])
        return true
    }
    func musicPrev() { sendCommand(["playlist-prev", "weak"]) }

    /// Play the queue's song at this place in the queue as it was handed
    /// over, now; the queue and its order (shuffled or not) stay as they
    /// are (the music page's Coming up, "play from here"; 2026-12-12).
    /// False when the queue has no such song.
    @discardableResult
    func musicJump(toQueueIndex index: Int) -> Bool {
        let ids = playlistIDs()
        guard let i = ids.firstIndex(where: { musicIDToOrig[$0] == index }) else { return false }
        sendCommand(["playlist-play-index", String(i)])
        setPaused(false)
        return true
    }

    // The engine as the Mac player's track keys use it (MusicTrackKeys):
    // its place in the playlist, the song's time and length, a move to a
    // place in the playlist.
    func musicPlaylistPlace() -> Int? { getIntProperty("playlist-pos") }
    func musicSongTime() -> Double { getDoubleProperty("time-pos") ?? 0 }
    func musicSongLength() -> Double { getDoubleProperty("duration") ?? 0 }
    func musicGo(toPlaylistPlace place: Int) { sendCommand(["playlist-play-index", String(place)]) }

    /// The playlist entry id of the song playing (nil: none).
    func musicCurrentEntryID() -> Int64? {
        guard let pos = getIntProperty("playlist-pos") else { return nil }
        let ids = playlistIDs()
        guard ids.indices.contains(pos) else { return nil }
        return Int64(ids[pos])
    }

    // Shuffle is a playlist mutation, not a queryable bool — track
    // the desired state (one player == one mpv == one session).
    private var musicShuffleOn = false

    func musicShuffle(on: Bool) {
        sendCommand([on ? "playlist-shuffle" : "playlist-unshuffle"])
        if on, let pos = getIntProperty("playlist-pos"), pos > 0 {
            // mpv shuffles the song playing too: the songs that land
            // before it were never played (2026-12-09). It goes first.
            sendCommand(["playlist-move", String(pos), "0"])
        }
        musicShuffleOn = on
    }

    /// mode: "off" | "all" | "one" — maps to mpv loop properties.
    func musicRepeat(mode: String) {
        switch mode {
        case "one":
            sendCommand(["set", "loop-file", "inf"])
            sendCommand(["set", "loop-playlist", "no"])
        case "all":
            sendCommand(["set", "loop-file", "no"])
            sendCommand(["set", "loop-playlist", "inf"])
        default:
            sendCommand(["set", "loop-file", "no"])
            sendCommand(["set", "loop-playlist", "no"])
        }
    }

    /// Now-playing snapshot for the music UI's ~1s poll. Shape mirrors
    /// the Linux /player/music/status JSON so music.js consumes both
    /// players identically.
    func musicStatus() -> [String: Any] {
        guard let mpv else { return musicStatus(MusicRead(), ids: []) }
        return musicStatus(Self.readMusic(MPVHandle(p: mpv)), ids: playlistIDs())
    }

    /// What the status needs from the engine, read in one go.
    struct MusicRead: Sendable {
        var pos = -1
        var time: Double?
        var duration: Double?
        var paused = false
        var title = ""
        var idle = true
        var loopFile = "no"
        var loopPlaylist = "no"
        /// Waiting for data, and seconds of it read ahead (streamHealth).
        var stalled = false
        var ahead: Double = 0
        /// The playlist's entry ids, when asked for (the copy kept was old).
        var ids: [Int]?
    }

    private struct MPVHandle: @unchecked Sendable { let p: OpaquePointer }

    private nonisolated static func readMusic(_ h: MPVHandle, ids: Bool = false) -> MusicRead {
        func str(_ name: String) -> String? {
            guard let c = mpv_get_property_string(h.p, name) else { return nil }
            defer { mpv_free(c) }
            return String(cString: c)
        }
        func int(_ name: String) -> Int? {
            guard let raw = str(name) else { return nil }
            return Int(raw) ?? Double(raw).map { Int($0.rounded()) }
        }
        var r = MusicRead()
        r.pos = int("playlist-pos") ?? -1
        r.time = str("time-pos").flatMap(Double.init)
        r.duration = str("duration").flatMap(Double.init)
        r.paused = str("pause")?.lowercased() == "yes"
        r.title = str("media-title") ?? ""
        r.idle = str("idle-active").map { $0.lowercased() == "yes" } ?? true
        r.loopFile = str("loop-file") ?? "no"
        r.loopPlaylist = str("loop-playlist") ?? "no"
        r.stalled = str("paused-for-cache")?.lowercased() == "yes"
        r.ahead = str("demuxer-cache-duration").flatMap(Double.init) ?? 0
        if ids {
            let count = int("playlist-count") ?? 0
            r.ids = (0..<max(0, count)).map { int("playlist/\($0)/id") ?? -1 }
        }
        return r
    }

    private func musicStatus(_ r: MusicRead, ids: [Int]) -> [String: Any] {
        let orig = ids.indices.contains(r.pos) ? musicIDToOrig[ids[r.pos]] ?? r.pos : r.pos
        let lf = r.loopFile, lp = r.loopPlaylist
        let repeatMode = (lf == "inf" || lf == "yes") ? "one" : (lp == "inf" || lp == "yes") ? "all" : "off"
        return [
            "ok": true,
            "pos": orig,
            "index": r.pos,
            "count": ids.count,
            "time": r.time ?? 0,
            "duration": r.duration ?? 0,
            "paused": r.paused,
            "title": r.title,
            "idle": r.idle,
            "shuffle": musicShuffleOn,
            "repeat": repeatMode,
            "stalled": r.stalled,
            "ahead": r.ahead,
            // The next songs in play order, as indices into the queue given
            // (the music channel's Coming up strip; Linux sends the same).
            "upcoming": upcoming(ids: ids, pos: r.pos, limit: 4, held: nil).map(\.orig),
        ]
    }

    /// Asked of the engine on a queue of its own, not the main thread
    /// (2026-12-11): the engine answers only between its own steps, and
    /// starting or dropping a song over a weak signal can hold it. nil
    /// while the last ask is still waiting (asks don't pile up).
    private static let statusQueue = DispatchQueue(label: "krevon.music-status", qos: .userInitiated)
    private var statusAsked = false
    /// When the ask still waiting began (the phone's stall log).
    private(set) var statusAskedAt: Date?

    func musicStatusOffMain() async -> [String: Any]? {
        guard let mpv, !statusAsked else { return nil }
        statusAsked = true
        statusAskedAt = Date()
        let h = MPVHandle(p: mpv)
        let gen = playlistGen
        let wantIDs = idsCache?.gen != gen
        let r = await withCheckedContinuation { (done: CheckedContinuation<MusicRead, Never>) in
            Self.statusQueue.async { done.resume(returning: Self.readMusic(h, ids: wantIDs)) }
        }
        statusAsked = false
        statusAskedAt = nil
        if let ids = r.ids, gen == playlistGen { idsCache = (gen, ids) }
        // The playlist changed while it was read: its entries on the next ask.
        guard let c = idsCache, c.gen == playlistGen else { return nil }
        return musicStatus(r, ids: c.ids)
    }

    // MARK: - Subtitles (CC button)

    /// Snapshot of current subtitle state for /player/subtitles/status.
    /// Mirrors the Linux player's response shape exactly so the
    /// Remote app + portal CC button consume both implementations
    /// identically.
    struct SubtitleStatus {
        let isOn: Bool
        let trackId: Int?
        let trackLabel: String?
        let availableTracks: Int
    }

    /// True when mpv has a subtitle track currently selected.
    /// mpv's `sid` property is "no" / "false" when nothing is
    /// selected, or a numeric track id when something is.
    func subtitlesActive() -> Bool {
        guard let raw = getStringProperty("sid") else { return false }
        let s = raw.lowercased()
        return s != "no" && s != "false" && !s.isEmpty
    }

    /// Turn on the music-channel OSD overlay. mpv auto-renders the
    /// embedded cover art as full-screen video when audio-display is
    /// 'attachment' (set globally at init); this adds a text block
    /// (artist / title / album) on top, driven entirely by mpv's
    /// property-expansion so there's no per-track Swift plumbing.
    /// Only fires when the file has an ID3/MP4/Vorbis title tag —
    /// video files typically don't, so leaving this on for non-music
    /// content is harmless.
    func applyMusicOSD() {
        // osd-level=1 keeps mpv's brief seek/pause flashes but hides
        // the running time+percentage line (levels 2/3 show that).
        // Our osd-msg1 text renders continuously regardless.
        setStringProperty("osd-level", "1")
        setStringProperty("osd-align-x", "left")
        setStringProperty("osd-align-y", "bottom")
        // Plain text — no icons. osd-msg1 only supports property-
        // expansion (no ASS override tags) so per-line font sizing
        // isn't available either. media-title auto-resolves to the
        // ID3/MP4/Vorbis title tag when present, falling back to
        // filename stem; artist + album render only when tagged.
        setStringProperty(
            "osd-msg1",
            "${?metadata/by-key/artist:${metadata/by-key/artist}\\n}"
            + "${media-title}"
            + "${?metadata/by-key/album:\\n${metadata/by-key/album}}"
        )
    }

    /// Restore default OSD behavior — called on any non-music tune so
    /// the text overlay + its left/bottom alignment don't leak into
    /// TV/guide/PPV playback. The defaults below match mpv's built-in
    /// osd defaults (level=1, top-left alignment).
    func clearMusicOSD() {
        setStringProperty("osd-msg1", "")
        setStringProperty("osd-level", "1")
        setStringProperty("osd-align-x", "left")
        setStringProperty("osd-align-y", "top")
    }

    /// Toggle subtitles. If currently off, sets sid="auto" which picks
    /// the first available subtitle track (mpv's standard "show me
    /// captions" semantic). If currently on, sets sid="no". Returns
    /// the new state so the route handler can echo it back without
    /// a second property read.
    /// CYCLE subtitles: off → track 1 → track 2 → … → off. The remote's
    /// subtitle button drives this. With one track it behaves like the
    /// old on/off toggle; with several it steps through each then off.
    /// Remembers the landed track's language (sticky) so the choice
    /// carries across clip transitions, and marks the channel
    /// user-touched so the per-show auto-on default doesn't fight it.
    /// Returns true when subtitles ended up ON.
    @discardableResult
    func toggleSubtitles() -> Bool {
        let subs = subtitleTrackIdsInOrder()
        guard !subs.isEmpty else {
            NSLog("[VideoPlayer] cycleSubtitles: no sub tracks available — no-op")
            return false
        }
        subUserTouched = true
        // Current position among the ordered sub track ids, or -1 = off.
        let curSid = getIntProperty("sid")
        let cur = subs.firstIndex(where: { $0 == curSid }) ?? -1
        var nxt = cur + 1
        if nxt >= subs.count { nxt = -1 }   // past last track → off

        if nxt == -1 {
            setStringProperty("sid", "no")
            userPrefersSubtitlesOn = false
            stickySubLang = nil
            return false
        }
        let tid = subs[nxt]
        setStringProperty("sid", "\(tid)")
        setStringProperty("sub-visibility", "yes")
        userPrefersSubtitlesOn = true
        stickySubLang = subtitleTrackLang(forId: tid)
        return true
    }

    /// Ordered mpv ids of every subtitle track in the current file.
    private func subtitleTrackIdsInOrder() -> [Int] {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return [] }
        var ids: [Int] = []
        for i in 0..<total {
            if getStringProperty("track-list/\(i)/type") == "sub",
               let id = getIntProperty("track-list/\(i)/id") {
                ids.append(id)
            }
        }
        return ids
    }

    /// mpv-style language alias set for a stored ISO code (lowercased).
    private static func subLangAliases(_ code: String) -> Set<String> {
        switch code.lowercased() {
        case "eng", "en", "english": return ["eng", "en", "english"]
        case "jpn", "ja", "jp", "japanese": return ["jpn", "ja", "jp", "japanese"]
        case "spa", "es", "spanish": return ["spa", "es", "spanish"]
        case "fra", "fre", "fr", "french": return ["fra", "fre", "fr", "french"]
        default: return [code.lowercased()]
        }
    }

    /// First sub track whose language is in `want`, external (sidecar)
    /// tracks preferred over embedded. nil when none match.
    private func subtitleTrackId(matchingLangs want: Set<String>) -> Int? {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return nil }
        for externalPref in [true, false] {
            for i in 0..<total where getStringProperty("track-list/\(i)/type") == "sub" {
                let l = (getStringProperty("track-list/\(i)/lang") ?? "").lowercased()
                let extRaw = getStringProperty("track-list/\(i)/external") ?? ""
                let isExt = (extRaw == "yes" || extRaw == "true")
                if want.contains(l) && isExt == externalPref {
                    return getIntProperty("track-list/\(i)/id")
                }
            }
        }
        return nil
    }

    /// Re-assert the viewer's manual cycle choice on a fresh clip:
    /// the matching-language track (external preferred); with no
    /// language to match — the chosen track was untagged, or this clip
    /// has none in it — its first sub track. Off only when they cycled
    /// to off. 2026-10-10: RWBY Ice Queendom's one subtitle track
    /// has no language tag, so CC-on remembered nothing and the
    /// commercial break switched subtitles off for the rest of the show.
    private func reapplyStickySub() {
        guard userPrefersSubtitlesOn else {
            setStringProperty("sid", "no"); return
        }
        var id: Int? = nil
        if let lang = stickySubLang, !lang.isEmpty {
            id = subtitleTrackId(matchingLangs: Self.subLangAliases(lang))
        }
        if let id = id ?? firstSubtitleTrackId() {
            setStringProperty("sid", "\(id)")
            setStringProperty("sub-visibility", "yes")
        } else {
            setStringProperty("sid", "no")
        }
    }

    /// Decide + apply the subtitle state for the freshly-loaded clip.
    /// Precedence: manual cycle choice (sticky) > per-show preferred
    /// subtitle language (auto-on, looked up by clip path) > global
    /// "subtitles default on" (first track) > off. Called from
    /// FILE_LOADED (embedded tracks) and after sidecar attach (so
    /// matching .srt/.vtt sidecars are picked once present).
    func reapplySubsForClip(path: String?) {
        if subUserTouched { reapplyStickySub(); return }
        if let p = path.flatMap(MediaPaths.libraryPath(forClip:)),
           let lang = ScheduleReader.preferredSubtitleLang(forPath: p),
           let id = subtitleTrackId(matchingLangs: Self.subLangAliases(lang)) {
            setStringProperty("sid", "\(id)")
            setStringProperty("sub-visibility", "yes")
            return
        }
        if userPrefersSubtitlesOn, let first = firstSubtitleTrackId() {
            setStringProperty("sid", "\(first)")
        } else {
            setStringProperty("sid", "no")
        }
    }

    /// The language tag of the sub track with the given id (or nil).
    private func subtitleTrackLang(forId tid: Int) -> String? {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return nil }
        for i in 0..<total {
            if getStringProperty("track-list/\(i)/type") == "sub",
               getIntProperty("track-list/\(i)/id") == tid {
                let lang = getStringProperty("track-list/\(i)/lang") ?? ""
                return lang.isEmpty ? nil : lang
            }
        }
        return nil
    }

    /// Return the mpv track id of the first sub-type track, or nil
    /// if the file has no subtitle tracks. Used by toggleSubtitles
    /// to bind sid to a real track instead of relying on "auto".
    private func firstSubtitleTrackId() -> Int? {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return nil }
        for i in 0..<total {
            if let type = getStringProperty("track-list/\(i)/type"), type == "sub" {
                return getIntProperty("track-list/\(i)/id")
            }
        }
        return nil
    }

    /// Snapshot used by /player/subtitles/status. Reads track-list
    /// piece by piece since mpv's complex-property serialization to
    /// a single string is unreliable across versions.
    func subtitleStatus() -> SubtitleStatus {
        let isOn = subtitlesActive()
        let count = subtitleTrackCount()
        var trackId: Int?
        var trackLabel: String?
        if isOn {
            trackId = getIntProperty("sid")
            trackLabel = selectedSubtitleTrackLabel()
        }
        return SubtitleStatus(
            isOn: isOn,
            trackId: trackId,
            trackLabel: trackLabel,
            availableTracks: count
        )
    }

    /// Count tracks of type "sub" in mpv's track-list. Lets the UI
    /// hide the CC button entirely on files with zero subtitle tracks.
    private func subtitleTrackCount() -> Int {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return 0 }
        var subs = 0
        for i in 0..<total {
            if let type = getStringProperty("track-list/\(i)/type"), type == "sub" {
                subs += 1
            }
        }
        return subs
    }

    /// Lang or title of the currently-selected subtitle track. Used
    /// in /player/subtitles/status responses so the Remote can show
    /// "CC: English" instead of just "CC ON".
    private func selectedSubtitleTrackLabel() -> String? {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return nil }
        for i in 0..<total {
            guard let type = getStringProperty("track-list/\(i)/type"), type == "sub" else { continue }
            let selected = getBoolProperty("track-list/\(i)/selected") ?? false
            if selected {
                if let lang = getStringProperty("track-list/\(i)/lang"), !lang.isEmpty { return lang }
                if let title = getStringProperty("track-list/\(i)/title"), !title.isEmpty { return title }
                if let id = getIntProperty("track-list/\(i)/id") { return "Track \(id)" }
                return "Subtitles"
            }
        }
        return nil
    }

    /// Relative seek by `seconds` (positive = forward).
    func seekRelative(_ seconds: Int) {
        sendCommand(["seek", "\(seconds)", "relative"])
    }

    /// Absolute seek (seconds from start). Used by the music
    /// channel's scrubber endpoint — parity with Linux
    /// /player/music/seek/{position}.
    func seekAbsolute(_ seconds: Int) {
        sendCommand(["seek", "\(seconds)", "absolute", "exact"])
    }

    /// Add a subtitle track via URL. mpv fetches the file (using
    /// http-header-fields for auth) and exposes it as a selectable
    /// sub track. Used by the PPV path to attach sidecar .srt/.vtt
    /// files that mpv's --sub-auto can't discover over HTTP streaming.
    ///
    /// Uses the `auto` flag so the track is loaded but NOT selected.
    /// (`cached` actually SELECTS the track in mpv — that force-
    /// showed subs ignoring the viewer's default-off setting.)
    /// Subtitles stay off by default; the user toggles them on with
    /// the CC button (toggleSubtitles → explicit `sid=<track id>`).
    func addSubtitleURL(_ url: URL, title: String? = nil, lang: String? = nil) {
        // sub-add <url> [<flags> [<title> [<lang>]]]. The language is
        // given rather than left to mpv's guess from the file name, so
        // the per-show preferred subtitle language finds the sidecar.
        var args = ["sub-add", url.isFileURL ? url.path : url.absoluteString, "auto", title ?? ""]
        if let lang, !lang.isEmpty { args.append(lang) }
        sendCommand(args)
    }

    // MARK: - a stream in place of the file (the phone)

    /// Subtitles that come with a stream rather than beside a file (the
    /// phone's copies at a quality: the server's WebVTT tracks), keyed by
    /// the stream's address; added when that stream has loaded.
    var streamSubtitles: [String: [(url: URL, lang: String)]] = [:]

    /// A stream's subtitle tracks, fetched: the server's address of each →
    /// its copy on this device.
    private var streamSubtitleFiles: [URL: URL] = [:]

    private nonisolated static var streamSubtitleFolder: URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("krevon-stream-subs", isDirectory: true)
    }

    /// The stream's subtitles are fetched by the app, to the side, and
    /// handed to the player as files. Given the server's addresses, the
    /// player fetched them itself in the middle of playing: the server
    /// makes a track by reading the whole episode (20 s and more), and
    /// until it answered the picture did not come up while the sound
    /// played on, and the app answered no touch (every question it asks
    /// the player waited behind that fetch; a phone on cellular,
    /// 2026-12-13: 45 s of sound with no picture).
    private func attachStreamSubtitles() {
        guard let path = getStringProperty("path"),
              let subs = streamSubtitles[path], !subs.isEmpty else { return }
        Task { [weak self] in
            for sub in subs {
                guard let self else { return }
                let local: URL
                if let have = self.streamSubtitleFiles[sub.url] {
                    local = have
                } else {
                    guard let got = await Self.fetchStreamSubtitle(sub.url) else { continue }
                    self.streamSubtitleFiles[sub.url] = got
                    local = got
                }
                // Another programme, or the stream let go, while it was fetched.
                guard self.getStringProperty("path") == path, self.streamSubtitles[path] != nil else { return }
                self.addSubtitleURL(local, title: sub.lang, lang: sub.lang)
            }
            guard let self, self.getStringProperty("path") == path else { return }
            self.reapplySubsForClip(path: path)
        }
    }

    private nonisolated static func fetchStreamSubtitle(_ url: URL) async -> URL? {
        var request = URLRequest(url: url)
        request.timeoutInterval = 180            // the server may be making the track right now
        guard let (data, response) = try? await URLSession.shared.masterData(for: request),
              let code = (response as? HTTPURLResponse)?.statusCode, code == 200 || code == 206,
              !data.isEmpty else { return nil }
        let folder = streamSubtitleFolder
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent(UUID().uuidString + ".vtt")
        do {
            try data.write(to: file, options: .atomic)
            return file
        } catch {
            return nil
        }
    }

    /// The stream was let go: its subtitle copies go too.
    func forgetStreamSubtitleFiles() {
        streamSubtitleFiles = [:]
        try? FileManager.default.removeItem(at: Self.streamSubtitleFolder)
    }

    /// The same programme from another copy (the phone's stream quality),
    /// at `seconds`: the file is replaced, so the list doesn't end and the
    /// episode or movie carries on as it was.
    /// `sound`: the file's sound track to play (mpv's id), for the file
    /// itself; a stream carries one and plays that (nil).
    func switchStream(to url: URL, at seconds: Double, sound: Int? = nil) {
        let target = url.isFileURL ? url.path : url.absoluteString
        var opts = "start=\(max(0, seconds)),aid=\(sound.map(String.init) ?? "auto")"
        // The language the file was loaded in holds for its other copy
        // (the file after the stream played its first track otherwise).
        if sound == nil, let lang = viewerAudioLang ?? loadedAudioLang, !lang.isEmpty {
            opts += ",alang=\(lang)"
        }
        sendCommand(["loadfile", target, "replace", "-1", opts])
    }

    /// The language the last file was asked for in (queueEntry).
    private var loadedAudioLang: String?

    /// A file was opened at another of the server's addresses than the one
    /// it was queued with (the phone's diary notes it).
    var onOpenedElsewhere: (() -> Void)?

    // MARK: - Sound tracks (the phone's menu)

    /// A language the viewer picked from the sound-track menu: the next
    /// files start in it (over the show's own), until it is cleared.
    var viewerAudioLang: String?

    struct SoundTrack: Equatable {
        /// mpv's id (`aid`): the file's sound tracks count from 1.
        let id: Int
        let lang: String
        let title: String
        let channels: Int
        let selected: Bool
    }

    /// The sound tracks of the file that plays, in the file's order.
    func soundTracks() -> [SoundTrack] {
        let total = getIntProperty("track-list/count") ?? 0
        guard total > 0 else { return [] }
        var out: [SoundTrack] = []
        for i in 0..<total where getStringProperty("track-list/\(i)/type") == "audio" {
            guard let id = getIntProperty("track-list/\(i)/id") else { continue }
            out.append(SoundTrack(
                id: id,
                lang: (getStringProperty("track-list/\(i)/lang") ?? "").lowercased(),
                title: getStringProperty("track-list/\(i)/title") ?? "",
                channels: getIntProperty("track-list/\(i)/demux-channel-count") ?? 0,
                selected: getBoolProperty("track-list/\(i)/selected") ?? false))
        }
        return out
    }

    /// Plays that sound track of the file (no pause, no reload).
    func pickSoundTrack(id: Int) {
        setStringProperty("aid", "\(id)")
    }

    private var savedStreamSettings: (cacheSecs: String?, lavf: String?)?

    /// Settings for playing the server's stream on the phone (on) or
    /// files (off, put back as they were):
    /// - read about a minute and a half ahead: the stream is made a piece
    ///   at a time as asked for, and reading an hour ahead (the files'
    ///   setting) had the server make the whole episode at once;
    /// - ffmpeg's HLS reader without its own persistent or parallel
    ///   connections, which it can't use through mpv's networking (it
    ///   turned them off itself, with a warning at every load).
    func useStreamSettings(_ on: Bool) {
        if on {
            if savedStreamSettings == nil {
                savedStreamSettings = (getStringProperty("cache-secs"), getStringProperty("demuxer-lavf-o"))
            }
            setStringProperty("cache-secs", "90")
            setStringProperty("demuxer-lavf-o", "http_persistent=0,http_multiple=0")
        } else if let saved = savedStreamSettings {
            if let c = saved.cacheSecs { setStringProperty("cache-secs", c) }
            setStringProperty("demuxer-lavf-o", saved.lavf ?? "")
            savedStreamSettings = nil
        }
    }

    /// How a stream is keeping up: waiting for data, seconds of it read
    /// ahead, paused by the viewer, and where it is.
    func streamHealth() -> (stalled: Bool, ahead: Double, paused: Bool, time: Double) {
        (getBoolProperty("paused-for-cache") ?? false,
         getDoubleProperty("demuxer-cache-duration") ?? 0,
         getBoolProperty("pause") ?? false,
         getDoubleProperty("time-pos") ?? 0)
    }

    /// Discover + sub-add sidecar subtitles for the clip mpv just
    /// loaded — scheduled channels, PPV and TV Shows alike (the one
    /// attach path since 2026-11-28; PPV and TV Shows used to run a
    /// second one, which added PPV's sidecars twice). mpv's `path` is the
    /// master /media/stream URL; we swap it to /media/subs, ask
    /// master which .srt/.vtt match, and sub-add each (`cached` — not
    /// auto-selected). If the viewer has CC sticky-on for this
    /// channel, the first track is selected once attached. Off the
    /// hot path: the HTTP round-trip runs in a detached Task and a
    /// generation+path guard drops the result if the clip advanced.
    func attachSidecarsForCurrentClip() {
        guard let path = getStringProperty("path"),
              path.contains("/media/stream/") else { return }
        let gen = loadGeneration
        if lastSidecarClipPath == path && lastSidecarClipGen == gen {
            return
        }
        lastSidecarClipPath = path
        lastSidecarClipGen = gen
        let secret = SettingsStore.shared.current.cachedMediaSecret
        Task { [weak self] in
            let subsStr = path.replacingOccurrences(
                of: "/media/stream/", with: "/media/subs/")
            guard let subsURL = URL(string: subsStr) else { return }
            var req = URLRequest(url: subsURL)
            req.httpMethod = "GET"
            req.timeoutInterval = 5
            if !secret.isEmpty {
                req.setValue(secret, forHTTPHeaderField: "X-Krevon-Media-Auth")
            }
            guard
                let (data, response) = try? await URLSession.shared.masterData(for: req),
                let http = response as? HTTPURLResponse, http.statusCode == 200,
                let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                let subs = json["subs"] as? [[String: Any]], !subs.isEmpty
            else { return }
            guard
                let scheme = subsURL.scheme, let host = subsURL.host
            else { return }
            var origin = "\(scheme)://\(host)"
            if let port = subsURL.port { origin += ":\(port)" }
            let sorted = subs.sorted {
                (($0["url"] as? String) ?? "") < (($1["url"] as? String) ?? "")
            }
            await MainActor.run {
                guard let self else { return }
                // Clip advanced (channel change / next item) while the
                // fetch was in flight — don't pollute the new file.
                guard self.loadGeneration == gen,
                      self.getStringProperty("path") == path else { return }
                var added = 0
                for entry in sorted {
                    guard let subPath = entry["url"] as? String,
                          let subURL = URL(string: origin + subPath) else { continue }
                    let label = (entry["lang"] as? String) ?? ""
                    self.addSubtitleURL(subURL, title: label, lang: label)
                    added += 1
                }
                if added > 0 {
                    // Now that sidecars are attached, apply the right
                    // subtitle state (manual cycle choice > per-show
                    // default > global default-on > off). Picks the
                    // matching-language sidecar when a default applies.
                    self.reapplySubsForClip(path: path)
                }
            }
        }
    }

    /// Read a double-valued property from mpv. Used for time-pos
    /// and duration where the integer rounding done by getIntProperty
    /// would discard sub-second precision the transport overlay
    /// wants for smooth bar fill.
    /// The playing video's frame rate and size, once the engine knows them
    /// (nil before that): the Apple TV matches the TV's frame rate to it
    /// for movies and episodes (DisplayMatch).
    func videoFormat() -> (fps: Double, width: Int, height: Int)? {
        let fps = getDoubleProperty("container-fps") ?? getDoubleProperty("estimated-vf-fps") ?? 0
        guard fps > 1, let w = getIntProperty("video-params/w"), let h = getIntProperty("video-params/h"),
              w > 0, h > 0 else { return nil }
        return (fps, w, h)
    }

    private func getDoubleProperty(_ name: String) -> Double? {
        guard let mpv else { return nil }
        guard let cStr = mpv_get_property_string(mpv, name) else { return nil }
        defer { mpv_free(cStr) }
        return Double(String(cString: cStr))
    }

    /// Read an integer property from mpv via mpv_get_property_string.
    /// mpv stringifies float properties like `volume` as
    /// `"100.000000"`, which `Int()` won't parse — go through Double
    /// first so we handle both integer-shaped and float-shaped values.
    private func getIntProperty(_ name: String) -> Int? {
        guard let mpv else { return nil }
        guard let cStr = mpv_get_property_string(mpv, name) else { return nil }
        defer { mpv_free(cStr) }
        let raw = String(cString: cStr)
        if let i = Int(raw) { return i }
        if let d = Double(raw) { return Int(d.rounded()) }
        return nil
    }

    /// Read a boolean property (mpv returns "yes"/"no").
    private func getBoolProperty(_ name: String) -> Bool? {
        guard let mpv else { return nil }
        guard let cStr = mpv_get_property_string(mpv, name) else { return nil }
        defer { mpv_free(cStr) }
        let s = String(cString: cStr).lowercased()
        return s == "yes" || s == "true"
    }

    /// Read any property as its raw string. mpv stringifies everything
    /// it can — useful for properties like `sid` that can be "no" /
    /// numeric / "auto" depending on state, and for indexed property
    /// paths like "track-list/N/type".
    private func getStringProperty(_ name: String) -> String? {
        guard let mpv else { return nil }
        guard let cStr = mpv_get_property_string(mpv, name) else { return nil }
        defer { mpv_free(cStr) }
        return String(cString: cStr)
    }

    /// Squeezed end credits: the credits box, as screen fractions
    /// (left, right, top, bottom margins) — it fills the right column
    /// from the promo's divider to the screen edge, top level with the
    /// promo header. Same numbers as the Linux tuner's _SQUEEZE_BOX.
    static let squeezeBox = SqueezeModel.box

    /// Move the picture `t` of the way into the credits box (0 = full
    /// frame, 1 = squeezed). mpv's own margins, so the GL view never
    /// resizes; SwiftUI fills the space around it.
    func setSqueeze(_ t: Double) {
        let k = max(0, min(1, t))
        let b = Self.squeezeBox
        setStringProperty("video-align-x", "0")
        setStringProperty("video-align-y", "0")
        setStringProperty("video-margin-ratio-left", String(format: "%.4f", b.left * k))
        setStringProperty("video-margin-ratio-right", String(format: "%.4f", b.right * k))
        setStringProperty("video-margin-ratio-top", String(format: "%.4f", b.top * k))
        setStringProperty("video-margin-ratio-bottom", String(format: "%.4f", b.bottom * k))
    }

    #if DEBUG
    /// Testing (the Apple TV's display test): set an engine property, and
    /// play a file on a loop, muted.
    func debugSet(_ name: String, _ value: String) { setStringProperty(name, value) }
    func debugLoop(_ url: URL) {
        guard let mpv else { return }
        setStringProperty("mute", "yes")
        setStringProperty("loop-file", "inf")
        var args: [UnsafePointer<CChar>?] = []
        let parts = ["loadfile", url.absoluteString, "replace"].map { strdup($0) }
        defer { parts.forEach { free($0) } }
        args = parts.map { UnsafePointer($0) } + [nil]
        playlistGen &+= 1
        _ = args.withUnsafeMutableBufferPointer { mpv_command(mpv, $0.baseAddress) }
    }
    #endif

    /// Write a property by string. mpv parses the string into the
    /// property's actual type (int/bool/etc) internally.
    private func setStringProperty(_ name: String, _ value: String) {
        guard let mpv else { return }
        let result = mpv_set_property_string(mpv, name, value)
        if result < 0 {
            NSLog("%@", "[VideoPlayer] mpv_set_property_string \(name)=\(value) failed: \(mpvErrorString(result))")
        }
    }

    // MARK: - Command helpers

    /// Send a command to mpv via mpv_command. mpv expects an array of
    /// C strings, null-terminated. Bridging from Swift is verbose but
    /// straightforward.
    @discardableResult
    private func sendCommand(_ args: [String]) -> Bool {
        guard let mpv else { return false }
        // Anything but a music queue replacing what plays: the next entry
        // is no longer read ahead (a channel's next clip shouldn't be).
        if musicPrefetch, !buildingMusicQueue, let c = args.first,
           c == "playlist-clear" || (c == "loadfile" && args.count > 2 && args[2] == "replace") {
            musicPrefetch = false
            setStringProperty("prefetch-playlist", "no")
        }

        // Allocate C strings; libmpv reads them synchronously so we can
        // free them after the call returns.
        let cStrings: [UnsafeMutablePointer<CChar>?] = args.map { strdup($0) }
        defer { cStrings.forEach { free($0) } }

        var ptrs: [UnsafePointer<CChar>?] = cStrings.map { UnsafePointer($0) }
        ptrs.append(nil)  // null-terminate

        if let c = args.first, Self.playlistCommands.contains(c) {
            playlistGen &+= 1
        }
        let result = ptrs.withUnsafeMutableBufferPointer { buf in
            mpv_command(mpv, buf.baseAddress)
        }
        if result < 0 {
            NSLog("%@", "[VideoPlayer] mpv_command \(args.first ?? "?") failed: \(mpvErrorString(result))")
        }
        return result >= 0
    }

    // MARK: - Event drainage

    /// Drain pending events from mpv. Called from the wakeup callback
    /// (hopped to main). Calls mpv_wait_event(0) in a loop until queue
    /// is empty (event id == MPV_EVENT_NONE).
    fileprivate func drainEvents() {
        guard let mpv else { return }
        while true {
            guard let eventPtr = mpv_wait_event(mpv, 0) else { return }
            let event = eventPtr.pointee
            if event.event_id == MPV_EVENT_NONE { return }
            handleEvent(event)
        }
    }

    private func handleEvent(_ event: mpv_event) {
        switch event.event_id {
        case MPV_EVENT_PROPERTY_CHANGE:
            guard let dataPtr = event.data else { return }
            let prop = dataPtr.bindMemory(to: mpv_event_property.self, capacity: 1).pointee
            let propName = String(cString: prop.name)
            if propName == "playlist-pos", prop.format == MPV_FORMAT_INT64,
               let valuePtr = prop.data {
                let pos = valuePtr.bindMemory(to: Int64.self, capacity: 1).pointee
                handlePlaylistPosChanged(Int(pos))
            }

        case MPV_EVENT_HOOK:
            // The engine waits here until it is told to go on: always told,
            // whatever happens to the address.
            guard let dataPtr = event.data else { return }
            let hook = dataPtr.bindMemory(to: mpv_event_hook.self, capacity: 1).pointee
            #if os(iOS)
            if let asked = getStringProperty("stream-open-filename"),
               asked.hasPrefix("http"), let url = URL(string: asked) {
                let now = ServerAddresses.shared.rebase(url).absoluteString
                if now != asked {
                    setStringProperty("stream-open-filename", now)
                    onOpenedElsewhere?()
                }
            }
            #endif
            if let mpv { mpv_hook_continue(mpv, hook.id) }

        case MPV_EVENT_START_FILE:
            if let dataPtr = event.data {
                let sf = dataPtr.bindMemory(to: mpv_event_start_file.self, capacity: 1).pointee
                listEndGate.fileStarted(entryId: sf.playlist_entry_id)
            }

        case MPV_EVENT_FILE_LOADED:
            #if !os(macOS)
            // The Apple TV and iPhone: what the sound is going out through,
            // when it is not what was last logged.
            SoundRouteLog.note("as a file starts")
            #endif
            // mpv has parsed the file header and the track-list is
            // populated, but no frames have been decoded yet — the
            // right moment to query subtitle tracks and re-apply the
            // user's sticky CC preference for this channel. Without
            // this, going show → commercial → show resets sid=no
            // (per the init defaults) and the user's CC toggle gets
            // silently undone every clip transition.
            // Apply subtitles for embedded tracks now (manual cycle
            // choice > per-show preferred language > global default-on
            // > off). Sidecars are attached just below; their reapply
            // re-runs this once the .srt/.vtt tracks exist.
            reapplySubsForClip(path: getStringProperty("path"))
            // Scheduled-channel content streams as a single video URL
            // with no adjacent .srt mpv can see (sub-auto=no), so ask
            // master's /media/subs for sidecars matching THIS clip and
            // sub-add them — otherwise the CC button has no track to
            // turn on for regular shows (Hill Street Blues
            // subs un-toggleable on a normal channel, 2026-05-16).
            // Covers PPV and on-demand TV Shows episodes too.
            attachSidecarsForCurrentClip()
            attachStreamSubtitles()

        case MPV_EVENT_PLAYBACK_RESTART:
            // First decoded frame of the new file is on the surface.
            // Drop the channel-transition black overlay so the user
            // sees the new channel video instead of the previous
            // channel's frozen last frame.
            Task { @MainActor in PlayerState.shared.endChannelTransition() }
            // start= dropped? Put the first item where the tune said.
            // hr-seek=yes (set at init) makes it frame-accurate.
            if resumeCheckPending, currentListIndex == firstItemIndexForLoad,
               firstItemResumeOffset > 0 {
                resumeCheckPending = false
                let pos = getDoubleProperty("time-pos") ?? 0
                if abs(pos - firstItemResumeOffset) > 1.0 {
                    NSLog("%@", String(format: "[VideoPlayer] start= landed at %.1fs, not %.1fs — seeking",
                                       pos, firstItemResumeOffset))
                    sendCommand(["seek", String(firstItemResumeOffset), "absolute", "exact"])
                }
            }

        case MPV_EVENT_LOG_MESSAGE:
            // mpv internal log. Subscribed via mpv_request_log_messages
            // at init. The event.data is mpv_event_log_message — we
            // copy out the prefix + level + text and forward to NSLog
            // so it lands in the player's captured stderr file.
            if let dataPtr = event.data {
                let msg = dataPtr.bindMemory(to: mpv_event_log_message.self, capacity: 1).pointee
                let prefix = msg.prefix.flatMap { String(cString: $0) } ?? "?"
                let level = msg.level.flatMap { String(cString: $0) } ?? "?"
                let text = msg.text.flatMap { String(cString: $0).trimmingCharacters(in: .whitespacesAndNewlines) } ?? ""
                if !text.isEmpty {
                    // Forward warn-and-up only. Each NSLog runs on the
                    // MAIN thread; forwarding v/debug/trace chatter
                    // during 24/7 playback was measurable overhead and
                    // the disk-growth driver (2026-06-10 review).
                    switch level {
                    case "fatal", "error", "warn":
                        NSLog("[mpv:%@/%@] %@", level, prefix, text)
                    default:
                        break
                    }
                }
            }

        case MPV_EVENT_END_FILE:
            // Per-entry end. mpv handles auto-advance via keep-open=no
            // and the playlist; we just log. The end-file event data
            // includes a `reason` field (eof / stop / quit / error /
            // redirect) — log it so we can tell "natural end" from
            // "couldn't open file." Reasons are documented in the
            // MPV_END_FILE_REASON_* enum.
            var reasonStr = "?"
            if let dataPtr = event.data {
                let efe = dataPtr.bindMemory(to: mpv_event_end_file.self, capacity: 1).pointee
                switch efe.reason {
                case MPV_END_FILE_REASON_EOF:      reasonStr = "eof"
                case MPV_END_FILE_REASON_STOP:     reasonStr = "stop"
                case MPV_END_FILE_REASON_QUIT:     reasonStr = "quit"
                case MPV_END_FILE_REASON_ERROR:    reasonStr = "error: \(mpvErrorString(efe.error))"
                case MPV_END_FILE_REASON_REDIRECT: reasonStr = "redirect"
                default:                            reasonStr = "?(raw=\(efe.reason.rawValue))"
                }
            }
            NSLog("%@", "[VideoPlayer] event: end-file reason=\(reasonStr)")
            // A song of a music queue that couldn't be played (no signal):
            // whoever plays the queue is told, so it can wait for the
            // connection instead of letting mpv run down the queue.
            if let dataPtr = event.data, let failed = onMusicLoadError {
                let efe = dataPtr.bindMemory(to: mpv_event_end_file.self, capacity: 1).pointee
                if efe.reason == MPV_END_FILE_REASON_ERROR { failed(efe.playlist_entry_id) }
            }

        case MPV_EVENT_IDLE:
            // mpv has no more files to play. This is our list-end signal.
            guard listEndGate.idleEndsList else {
                // The previous list's stop, not the end of this one.
                NSLog("[VideoPlayer] event: idle before this list started — not a list end")
                return
            }
            NSLog("[VideoPlayer] event: idle (playlist done)")
            if !listEndFired, let cb = onListEnd {
                listEndFired = true
                onListEnd = nil
                cb()
            }

        default:
            break
        }
    }

    private func handlePlaylistPosChanged(_ newPos: Int) {
        guard newPos >= 0, newPos < currentListSize else { return }
        currentListIndex = newPos
        let entry = currentEntries[newPos]
        NSLog("%@", "[VideoPlayer] playlist pos → \(newPos)/\(currentListSize - 1): \(entry.url.lastPathComponent)")
        onItemChanged?(newPos)
    }

    // MARK: - Error helper

    private func mpvErrorString(_ code: Int32) -> String {
        guard let cStr = mpv_error_string(code) else { return "error \(code)" }
        return String(cString: cStr)
    }
}

/// The phone's equalizer for music (2026-12-14): six bands, as the other
/// music apps have, this device's choice (Settings, Equalizer). It sits in
/// a song's own filter between its level and the limiter, so it shapes
/// music on the phone and iPad only: never a TV's sound, never a show's.
/// (The engine's `equalizer` filter is built for the iPhone and iPad only,
/// tools/build-engine.sh.) A song the server hasn't measured yet plays
/// through the house leveling, without it.
enum MusicEQ {
    /// The middle of each band, in Hz, and how wide it is, in octaves.
    static let bands: [(hz: Double, label: String, width: Double)] = [
        (60, "60", 1.4), (150, "150", 1.4), (400, "400", 1.4), (1000, "1K", 1.4), (2400, "2.4K", 1.6), (15000, "15K", 2.2)]
    /// How far a band goes, in dB, either way.
    static let reach = 12.0
    static let onKey = "krevon.music.eq.on"
    static let gainsKey = "krevon.music.eq.gains"

    static let presets: [(name: String, gains: [Double])] = [
        ("Flat", [0, 0, 0, 0, 0, 0]),
        ("More bass", [5, 3.5, 1, 0, 0, 0]),
        ("Less bass", [-5, -3.5, -1, 0, 0, 0]),
        ("More treble", [0, 0, 0, 1, 3, 5]),
        ("Less treble", [0, 0, 0, -1, -3, -5]),
        ("Voices", [-2, -1, 1.5, 3.5, 3, 0.5]),
        ("Quiet listening", [5, 2.5, 0, 0, 1.5, 4]),
        ("Rock", [4, 2.5, -1, 0.5, 2.5, 3.5]),
        ("Acoustic", [3.5, 2, 1, 1.5, 2.5, 2]),
        ("Electronic", [4.5, 3, 0, -1, 1.5, 4]),
        ("In the car", [4, 2, 0, 1, 2, 3]),
    ]

    static var on: Bool {
        get { UserDefaults.standard.bool(forKey: onKey) }
        set { UserDefaults.standard.set(newValue, forKey: onKey) }
    }

    /// Each band's dB, six of them, each within reach.
    static var gains: [Double] {
        get {
            let kept = (UserDefaults.standard.array(forKey: gainsKey) as? [Double]) ?? []
            return (0..<bands.count).map { i in i < kept.count ? min(reach, max(-reach, kept[i])) : 0 }
        }
        set { UserDefaults.standard.set(newValue.prefix(bands.count).map { min(reach, max(-reach, $0)) }, forKey: gainsKey) }
    }

    /// The preset these gains are, if they are one.
    static func preset(of gains: [Double]) -> String? {
        presets.first { p in zip(p.gains, gains).allSatisfy { abs($0 - $1) < 0.05 } && p.gains.count == gains.count }?.name
    }

    /// What goes into a song's filter after its level: "" when off or
    /// flat. Half the largest boost comes off first, so a boosted band
    /// leans on the limiter less.
    static func chain(on: Bool = MusicEQ.on, gains: [Double] = MusicEQ.gains) -> String {
        guard on, gains.contains(where: { abs($0) >= 0.1 }) else { return "" }
        var out = ""
        let boost = gains.max() ?? 0
        if boost > 0.1 { out += String(format: ",volume=%.1fdB", -boost / 2) }
        for (band, g) in zip(bands, gains) where abs(g) >= 0.1 {
            out += String(format: ",equalizer=f=%.0f:t=o:w=%.1f:g=%.1f", band.hz, band.width, g)
        }
        return out
    }
}
