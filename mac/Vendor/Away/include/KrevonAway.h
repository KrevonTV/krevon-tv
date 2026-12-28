// Away from home inside the app (the Mac player, the iPhone app and the
// Apple TV app): the app joins its owner's own Tailscale network through
// its Krevon server and opens a door on this device (127.0.0.1) to the
// server. The library is built from the server code's away/applelib (Go)
// by tools/build-away.sh into Vendor/Away/<platform>/libkrevonaway.a.
#ifndef KREVON_AWAY_H
#define KREVON_AWAY_H

#ifdef __cplusplus
extern "C" {
#endif

// Join as `name`, keeping this device's place in the folder `dir`. `key`: a
// key that joins without a sign-in (the first time); "" comes back as the
// device kept in dir. `control`: another control server's address; "" for
// Tailscale. 0: started; 1: already running; -1: the folder can't be used.
int KrevonAwayStart(const char *dir, const char *name, const char *key, const char *control);

// {"state","name","ips","door","error","version"} as JSON. Free it with
// KrevonAwayFree.
char *KrevonAwayStatus(void);

// Open (or open again) the door on this device, 127.0.0.1 at `port` (0: any
// free one), to `target` ("host:port" on the network). The port, or -1.
int KrevonAwayDoor(const char *target, int port);

// Leave the network for now; the device's place is kept in its folder.
void KrevonAwayStop(void);

// Sign this device out of the network and stop.
void KrevonAwayLogout(void);

void KrevonAwayFree(char *p);

#ifdef __cplusplus
}
#endif

#endif
