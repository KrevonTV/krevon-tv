// The same thing as krevon-away's second way (a TV's door to its server,
// ../main.go), as a library inside an app: the Mac player, the iPhone app
// and the Apple TV app. An app on an iPhone or an Apple TV can't start
// another program, so Tailscale runs inside the app itself (tsnet: no VPN
// on the device, nothing to install); the Mac player does it the same way
// so the three share one piece of code.
//
// The app joins its owner's own Tailscale network as one device, with a key
// its Krevon server handed it (krevon/away_join.py on the server), and
// opens a door on the device only (127.0.0.1) that leads to the server's
// place on that network. Nothing is answered on the network.
//
// Built as a C archive (krevon-apple's tools/build-away.sh) with the build
// tags ../build.sh names: Tailscale's own log upload is left out, and said
// off here as well.
//
//	KrevonAwayStart(dir, name, key, control)  join (or come back as the device kept in dir)
//	KrevonAwayStatus()                        {"state","name","ips","door","error","version"} as JSON
//	KrevonAwayDoor(target, port)              open (or open again) the door to target; the port, or -1
//	KrevonAwayStop()                          leave the network for now (the device is kept)
//	KrevonAwayLogout()                        sign the device out and stop
//	KrevonAwayFree(p)                         free a string this library returned
package main

/*
#include <stdlib.h>
*/
import "C"

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"sync"
	"time"
	"unsafe"

	"tailscale.com/envknob"
	"tailscale.com/tsnet"
)

const version = "1"

var (
	mu       sync.Mutex
	srv      *tsnet.Server
	fail     string
	door     net.Listener
	doorAddr string
)

func setError(format string, args ...any) {
	mu.Lock()
	fail = fmt.Sprintf(format, args...)
	mu.Unlock()
}

// KrevonAwayStart joins the network as `name`, keeping this device's place
// in `dir`. `key`: a key that joins without a sign-in (the first time);
// empty comes back as the device kept in dir. `control`: another control
// server's address (Headscale); empty: Tailscale. 0: started; 1: already
// running; -1: dir can't be used.
//
//export KrevonAwayStart
func KrevonAwayStart(dir, name, key, control *C.char) C.int {
	mu.Lock()
	defer mu.Unlock()
	if srv != nil {
		return 1
	}
	envknob.SetNoLogsNoSupport()
	folder := C.GoString(dir)
	if err := os.MkdirAll(folder, 0o700); err != nil {
		fail = fmt.Sprintf("couldn't keep this device's place: %v", err)
		return -1
	}
	_ = os.Chmod(folder, 0o700)
	fail = ""
	s := &tsnet.Server{
		Dir:        folder,
		Hostname:   C.GoString(name),
		AuthKey:    C.GoString(key),
		ControlURL: C.GoString(control),
		Logf:       func(string, ...any) {},
		UserLogf:   func(string, ...any) {},
	}
	srv = s
	go func() {
		if _, err := s.Up(context.Background()); err != nil {
			mu.Lock()
			if srv == s {
				fail = fmt.Sprintf("couldn't join the network: %v", err)
			}
			mu.Unlock()
		}
	}()
	return 0
}

// KrevonAwayStatus says where things are, as JSON. Free it with
// KrevonAwayFree.
//
//export KrevonAwayStatus
func KrevonAwayStatus() *C.char {
	out := map[string]any{"state": "Off", "name": "", "ips": []string{}, "door": "", "error": "", "version": version}
	mu.Lock()
	s := srv
	out["error"] = fail
	out["door"] = doorAddr
	mu.Unlock()
	if s != nil {
		out["state"] = "Starting"
		if lc, err := s.LocalClient(); err == nil {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			if st, err := lc.StatusWithoutPeers(ctx); err == nil {
				out["state"] = st.BackendState
				ips := []string{}
				for _, ip := range st.TailscaleIPs {
					ips = append(ips, ip.String())
				}
				out["ips"] = ips
				if st.Self != nil {
					out["name"] = strings.TrimSuffix(st.Self.DNSName, ".")
				}
			}
			cancel()
		}
	}
	b, _ := json.Marshal(out)
	return C.CString(string(b))
}

// KrevonAwayDoor opens the door on this device (127.0.0.1, at `port`; 0:
// any free one) to `target` ("host:port" on the network), closing the one
// that was open: an app that comes back to the front finds the system has
// closed what it was listening on, and opens it again. The port, or -1.
//
//export KrevonAwayDoor
func KrevonAwayDoor(target *C.char, port C.int) C.int {
	mu.Lock()
	s := srv
	old := door
	door, doorAddr = nil, ""
	mu.Unlock()
	if old != nil {
		_ = old.Close()
	}
	if s == nil {
		return -1
	}
	dst := C.GoString(target)
	var ln net.Listener
	var err error
	// The port just closed may take a moment to be free again.
	for i := 0; i < 10; i++ {
		ln, err = net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", int(port)))
		if err == nil {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	if err != nil {
		setError("couldn't open the door to the server: %v", err)
		return -1
	}
	mu.Lock()
	if srv != s {
		mu.Unlock()
		_ = ln.Close()
		return -1
	}
	door, doorAddr = ln, ln.Addr().String()
	mu.Unlock()
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				r, err := s.Dial(ctx, "tcp", dst)
				cancel()
				if err != nil {
					return
				}
				defer r.Close()
				done := make(chan struct{}, 2)
				go func() { _, _ = io.Copy(r, c); done <- struct{}{} }()
				go func() { _, _ = io.Copy(c, r); done <- struct{}{} }()
				<-done
			}(c)
		}
	}()
	return C.int(ln.Addr().(*net.TCPAddr).Port)
}

func stop(logout bool) {
	mu.Lock()
	s, ln := srv, door
	srv, door, doorAddr, fail = nil, nil, "", ""
	mu.Unlock()
	if ln != nil {
		_ = ln.Close()
	}
	if s == nil {
		return
	}
	if logout {
		if lc, err := s.LocalClient(); err == nil {
			ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
			_ = lc.Logout(ctx)
			cancel()
		}
	}
	_ = s.Close()
}

// KrevonAwayStop leaves the network for now. The device's place is kept in
// its folder: the next start comes back as the same device.
//
//export KrevonAwayStop
func KrevonAwayStop() { stop(false) }

// KrevonAwayLogout signs this device out of the network and stops. The app
// removes the folder afterwards.
//
//export KrevonAwayLogout
func KrevonAwayLogout() { stop(true) }

//export KrevonAwayFree
func KrevonAwayFree(p *C.char) { C.free(unsafe.Pointer(p)) }

func main() {}
