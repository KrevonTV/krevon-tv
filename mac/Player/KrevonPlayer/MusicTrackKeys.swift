//
//  MusicTrackKeys.swift
//  A track key held down on the Music channel runs through the song
//  (2026-12-12; the server's krevon/music_track_keys.py, the same rules).
//
//  On the Music channel the remote's rewind and fast-forward keys change
//  the song. Pressed, a key does so at once. Held, it now runs through the
//  song it was pressed on: the press has already changed the song by then
//  (a key isn't known to be held until it has been), so the first held
//  call goes back to the song the key was pressed on, at the place it was
//  at, and the calls after it move ten seconds each, twenty once the key
//  has been down two seconds, to the song's start or three seconds before
//  its end. A held key on a Mac did nothing after the first press.
//
//  Pure rules (Foundation only): the engine is reached through the
//  closures given, so tools/test-music-track-keys.sh can try them without
//  a player. The Mac player's adapter is in RemoteKeyHandler.swift.
//

import Foundation

struct MusicTrackKeys {
    /// A held call this soon after a press belongs to that press (a
    /// keyboard's first repeat comes after the system's key-repeat delay).
    static let holdAfterPress: TimeInterval = 1.5
    /// Held calls this far apart are one hold (they come every 0.2 s).
    static let holdGap: TimeInterval = 0.8
    static let step: Double = 10
    /// The key has been down two seconds after this many held calls.
    static let fastAfter = 10
    static let fastStep: Double = 20
    /// No further than this before the song's end (it plays out from there).
    static let endMargin: Double = 3

    struct Engine {
        /// The engine's place in its playlist (nil: nothing loaded).
        var place: () -> Int?
        /// The song's time and length, in seconds.
        var time: () -> Double
        var length: () -> Double
        /// The next song (+1) or the one before (−1).
        var step: (Int) -> Void
        /// To a place in the playlist.
        var go: (Int) -> Void
        /// To a time in the song.
        var seek: (Double) -> Void
        /// Call back once the song at this place is open.
        var whenOpen: (Int) -> Void
    }

    private struct Press { let direction: Int; let at: TimeInterval; let place: Int?; let time: Double }
    private struct Hold { var direction: Int; var last: TimeInterval; var ticks: Int; var pending: Double? }
    private var press: Press?
    private var hold: Hold?

    /// The key went down: the next song (or the one before), at once.
    mutating func pressed(_ direction: Int, engine: Engine, now: TimeInterval) {
        press = Press(direction: direction, at: now, place: engine.place(), time: engine.time())
        hold = nil
        engine.step(direction)
    }

    /// The key is still down: on through the song it was pressed on.
    /// Returns the place in the song the hold has reached.
    @discardableResult
    mutating func held(_ direction: Int, engine: Engine, now: TimeInterval) -> Double {
        if var h = hold, h.direction == direction, now - h.last <= Self.holdGap {
            h.ticks += 1
            h.last = now
            let step = h.ticks <= Self.fastAfter ? Self.step : Self.fastStep
            if let pending = h.pending {
                // The song gone back to is still opening: where it will
                // start moves on meanwhile.
                h.pending = max(0, pending + Double(direction) * step)
                hold = h
                return h.pending ?? 0
            }
            hold = h
            return move(Double(direction) * step, engine: engine)
        }
        let p = press
        press = nil
        hold = Hold(direction: direction, last: now, ticks: 1, pending: nil)
        if let p, p.direction == direction, now - p.at <= Self.holdAfterPress,
           let was = p.place, engine.place() != was {
            // The press changed the song: back to the one it was pressed
            // on, where it was and a step on.
            let to = max(0, p.time + Double(direction) * Self.step)
            hold?.pending = to
            engine.go(was)
            engine.whenOpen(was)
            return to
        }
        return move(Double(direction) * Self.step, engine: engine)
    }

    /// The song gone back to is open: to the place the hold has reached.
    mutating func opened(engine: Engine) {
        guard let to = hold?.pending else { return }
        hold?.pending = nil
        self.to(to, engine: engine)
    }

    private func move(_ delta: Double, engine: Engine) -> Double {
        to(engine.time() + delta, engine: engine)
    }

    @discardableResult
    private func to(_ wanted: Double, engine: Engine) -> Double {
        var to = max(0, wanted)
        let length = engine.length()
        if length > Self.endMargin { to = min(to, length - Self.endMargin) }
        engine.seek(to)
        return to
    }
}
