// Checks for Player/KrevonPlayer/MusicTrackKeys.swift. Not part of the
// app: tools/test-music-track-keys.sh compiles the two files together and
// runs them (the project has no test target). The same cases as the
// server's tests/test_music_track_keys.py.

import Foundation

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if ok { print("ok   \(what)") } else { failures += 1; print("FAIL \(what) (line \(line))") }
}

/// The engine, as far as the track keys use it: songs 200 s long.
final class Fake {
    var place: Int?
    var time: Double
    var length = 200.0
    var songs = 10
    var seeks: [Double] = []
    var waiting: Int?
    var now: TimeInterval = 100

    init(place: Int? = 3, time: Double = 40) { self.place = place; self.time = time }

    var engine: MusicTrackKeys.Engine {
        MusicTrackKeys.Engine(
            place: { self.place },
            time: { self.time },
            length: { self.length },
            step: { d in
                guard let p = self.place, (0..<self.songs).contains(p + d) else { return }
                self.place = p + d; self.time = 0
            },
            go: { p in self.place = p; self.time = 0 },
            seek: { t in self.seeks.append(t); self.time = t },
            whenOpen: { p in self.waiting = p })
    }
}

do {
    let e = Fake()
    var k = MusicTrackKeys()
    k.pressed(1, engine: e.engine, now: e.now)
    check(e.place == 4 && e.seeks.isEmpty, "a key pressed and let go changes the song at once")
}
do {
    let e = Fake(place: 3, time: 40)
    var k = MusicTrackKeys()
    k.pressed(1, engine: e.engine, now: e.now)
    e.now += 0.5
    let first = k.held(1, engine: e.engine, now: e.now)
    check(e.place == 3 && first == 50 && e.waiting == 3, "held: back to the song it was pressed on, a step on")
    e.now += 0.2; k.held(1, engine: e.engine, now: e.now)
    e.now += 0.2; k.held(1, engine: e.engine, now: e.now)
    check(e.seeks.isEmpty, "nothing is sought in a song not open yet")
    k.opened(engine: e.engine)
    check(e.seeks == [70], "once it is open: to where the hold has reached")
    e.now += 0.2
    check(k.held(1, engine: e.engine, now: e.now) == 80 && e.place == 3, "and on from there, ten seconds a call")
}
do {
    let e = Fake(place: 3, time: 120)
    var k = MusicTrackKeys()
    k.pressed(-1, engine: e.engine, now: e.now)
    e.now += 0.5
    check(k.held(-1, engine: e.engine, now: e.now) == 110 && e.place == 3, "rewind held runs back through the song it was pressed on")
    k.opened(engine: e.engine)
    e.now += 0.2
    check(k.held(-1, engine: e.engine, now: e.now) == 100, "ten seconds back a call")
}
do {
    let e = Fake(place: 0, time: 0)
    e.length = 2000
    var k = MusicTrackKeys()
    var places: [Double] = []
    for _ in 0..<13 { e.now += 0.2; places.append(k.held(1, engine: e.engine, now: e.now)) }
    let steps = zip(places, places.dropFirst()).map { $1 - $0 }
    check(Array(steps.prefix(9)) == Array(repeating: 10.0, count: 9) && Array(steps.suffix(2)) == [20, 20],
          "twenty seconds a call once the key has been down two seconds")
}
do {
    let e = Fake(place: 2, time: 185)
    var k = MusicTrackKeys()
    e.now += 0.2
    let a = k.held(1, engine: e.engine, now: e.now)
    e.now += 0.2
    let b = k.held(1, engine: e.engine, now: e.now)
    check(a == 195 && b == 197, "no further than three seconds before the end")
    let e2 = Fake(place: 2, time: 6)
    var k2 = MusicTrackKeys()
    e2.now += 0.2
    check(k2.held(-1, engine: e2.engine, now: e2.now) == 0, "and no further back than the start")
}
do {
    let e = Fake(place: 9, time: 30)
    var k = MusicTrackKeys()
    k.pressed(1, engine: e.engine, now: e.now)
    e.now += 0.5
    check(k.held(1, engine: e.engine, now: e.now) == 40 && e.waiting == nil,
          "a press that changed nothing (the last song) is not gone back from")
}
do {
    let e = Fake(place: 3, time: 40)
    var k = MusicTrackKeys()
    k.pressed(1, engine: e.engine, now: e.now)
    e.time = 12
    e.now += 5
    check(k.held(1, engine: e.engine, now: e.now) == 22 && e.place == 4, "a hold long after a press is its own")
}
do {
    let e = Fake(place: 3, time: 100)
    var k = MusicTrackKeys()
    e.now += 0.2; k.held(1, engine: e.engine, now: e.now)
    e.now += 0.2; k.held(1, engine: e.engine, now: e.now)
    e.now += 0.2
    check(e.time == 120 && k.held(-1, engine: e.engine, now: e.now) == 110, "the other key starts over")
}

if failures > 0 { print("\(failures) FAILED"); exit(1) }
print("all passed")
