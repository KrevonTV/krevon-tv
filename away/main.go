// krevon-away: the server reached away from home.
//
// A small program the Krevon server starts and keeps running when its owner
// turns on "Away from home". It joins the owner's own Tailscale network as
// one device (tsnet: Tailscale inside this program, no VPN on the computer
// and nothing to install), listens there, and passes each request to the
// server on this machine. The owner's TVs and phones that are on the same
// network reach the server through it from anywhere: no port opened on the
// router and no public address.
//
// What it is careful about:
//
//   - It listens on the tailnet only, unless its owner turned "Portal from
//     anywhere" on (-public): then it also answers at https://<its name> on
//     the public internet, through Tailscale Funnel. Every request that
//     comes in that way is marked (X-Krevon-Public), with the visitor's own
//     address, and the server gives such a request the portal's pages and
//     nothing a TV or a phone uses: no video, no database, no pairing.
//   - A request it passes on is marked as passed on (X-Forwarded-For with the
//     address it came from on the tailnet), and any such mark the sender put
//     there itself is dropped. The server gives a passed-on request no trust
//     for "being on this machine" or "being on the home network": it asks for
//     a paired TV's token or a sign-in, as from any other network.
//   - What it knows of the network (this device's key) is kept in its state
//     folder, which only the server's user may read.
//
// It talks to the server over its own pipes, so there is no extra port and
// no file to watch:
//
//	stdout  one JSON object per line, whenever something changes and every
//	        few seconds: {"state", "auth_url", "ips", "name", "https",
//	        "public", "port", "error", "version"}
//	stdin   "logout" (leave the network and forget this device) or "quit"
//
// The same program is the other end on a TV (a Linux or Windows player):
// with -forward it joins the network as that TV and, instead of answering
// there, opens a door on this machine only (127.0.0.1) that leads to the
// server's place on the network. The player uses that door when the
// server's home address doesn't answer: a TV away from home, with no
// Tailscale installed on it.
//
// Usage:
//
//	the server:  krevon-away -dir <state folder> -to 127.0.0.1:7979
//	             [-name krevon] [-port 7979] [-control <control server>]
//	             [-public]
//	a TV:        krevon-away -dir <state folder> -forward <server on the
//	             network, host:port> [-listen 127.0.0.1:0] -name krevon-<tv>
//	             [-control <control server>]
//
// KREVON_AWAY_AUTHKEY (the environment, never the command line, which other
// programs on the machine can read): a key that joins the network without a
// sign-in, when the server handed one out at pairing.
package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"tailscale.com/envknob"
	"tailscale.com/ipn"
	"tailscale.com/tsnet"
)

// version is what the status line says: raised when what this program
// says or takes changes, so the server can tell an older one.
var version = "3"

// publicHeader marks a request that came in from the public internet
// (Portal from anywhere). Only this program sets it.
const publicHeader = "X-Krevon-Public"

// Headers that say "this request was passed on by something". The server
// reads them to decide how far to trust a request, so a sender's own are
// never passed through: only what this program adds is.
var forwardHeaders = []string{
	"Cf-Connecting-Ip", "Cf-Ray", "X-Forwarded-For", "X-Forwarded-Host",
	"X-Forwarded-Proto", "X-Real-Ip", "Forwarded", "True-Client-Ip",
	publicHeader, directHeader,
}

type status struct {
	State   string   `json:"state"`    // NeedsLogin, Starting, Running, Stopped …
	AuthURL string   `json:"auth_url"` // where the owner signs in, when it is needed
	IPs     []string `json:"ips"`      // this device's addresses on the tailnet
	Name    string   `json:"name"`     // its full name there (no trailing dot)
	HTTPS   bool     `json:"https"`    // answering https://<name> too
	// Portal from anywhere: "" not asked for; "on" answering on the public
	// internet; "https" the network gives out no certificates yet; "rules"
	// the network's access rules don't allow it for this device; else why.
	Public  string `json:"public"`
	Port    int    `json:"port"`    // the plain port it answers on
	Forward string `json:"forward"` // a TV: the door on this machine to the server
	Expires string `json:"expires"` // when this device's sign-in runs out (RFC 3339); "": never
	Error   string `json:"error"`
	Version string `json:"version"`
}

type helper struct {
	srv  *tsnet.Server
	port int

	mu      sync.Mutex
	last    string // the last status line written
	https   bool
	public  string
	forward string
	fail    string
	out     *json.Encoder
}

func (h *helper) setError(format string, args ...any) {
	h.mu.Lock()
	h.fail = fmt.Sprintf(format, args...)
	h.mu.Unlock()
}

// say writes the status line when it differs from the last one written, or
// when force is set (the regular line that tells the server it is alive).
func (h *helper) say(force bool) {
	st := status{State: "Starting", Port: h.port, Version: version}
	h.mu.Lock()
	st.HTTPS, st.Public, st.Forward, st.Error = h.https, h.public, h.forward, h.fail
	h.mu.Unlock()
	if lc, err := h.srv.LocalClient(); err == nil {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		if s, err := lc.StatusWithoutPeers(ctx); err == nil {
			st.State, st.AuthURL = s.BackendState, s.AuthURL
			for _, ip := range s.TailscaleIPs {
				st.IPs = append(st.IPs, ip.String())
			}
			if s.Self != nil {
				st.Name = strings.TrimSuffix(s.Self.DNSName, ".")
				// A device its owner signed in is signed in for a time
				// (180 days unless the owner changed it or switched it
				// off for this device in Tailscale).
				if s.Self.KeyExpiry != nil && !s.Self.KeyExpiry.IsZero() {
					st.Expires = s.Self.KeyExpiry.UTC().Format(time.RFC3339)
				}
			}
		}
		cancel()
	}
	line, _ := json.Marshal(st)
	h.mu.Lock()
	defer h.mu.Unlock()
	if !force && string(line) == h.last {
		return
	}
	h.last = string(line)
	_ = h.out.Encode(st)
}

// proxy passes a request to the server on this machine, marked as passed on.
func (h *helper) proxy(target *url.URL, scheme string) http.Handler {
	p := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			for _, name := range forwardHeaders {
				r.Out.Header.Del(name)
			}
			r.SetURL(target)
			r.Out.Host = r.In.Host // the name it was asked at, for the server's own checks
			r.SetXForwarded()      // X-Forwarded-For/Host/Proto from the connection itself
			r.Out.Header.Set("X-Forwarded-Proto", scheme)
		},
		FlushInterval: -1, // streams (video, events) go out as they come
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, err error) {
			http.Error(w, "The Krevon server isn't answering.", http.StatusBadGateway)
		},
	}
	return p
}

type visitorKey struct{}

// visitor is the address a public connection was made from: Funnel passes
// connections on through Tailscale's own machines, and says whose it is.
func visitor(c net.Conn) string {
	if t, ok := c.(*tls.Conn); ok {
		c = t.NetConn()
	}
	if f, ok := c.(*ipn.FunnelConn); ok && f.Src.IsValid() {
		return f.Src.Addr().String()
	}
	return ""
}

// publicProxy passes a request from the public internet to the server,
// marked as one, with the visitor's own address as where it came from.
func (h *helper) publicProxy(target *url.URL) http.Handler {
	p := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			for _, name := range forwardHeaders {
				r.Out.Header.Del(name)
			}
			r.SetURL(target)
			r.Out.Host = r.In.Host
			r.SetXForwarded()
			if from, _ := r.In.Context().Value(visitorKey{}).(string); from != "" {
				r.Out.Header.Set("X-Forwarded-For", from)
			}
			r.Out.Header.Set("X-Forwarded-Proto", "https")
			r.Out.Header.Set(publicHeader, "1")
		},
		FlushInterval: -1,
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, err error) {
			http.Error(w, "The Krevon server isn't answering.", http.StatusBadGateway)
		},
	}
	return p
}

// servePublic answers on the public listener, remembering each
// connection's visitor for publicProxy.
func (h *helper) servePublic(ln net.Listener, handler http.Handler) {
	s := &http.Server{
		Handler: handler, ReadHeaderTimeout: 20 * time.Second,
		ConnContext: func(ctx context.Context, c net.Conn) context.Context {
			return context.WithValue(ctx, visitorKey{}, visitor(c))
		},
	}
	if err := s.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) && !errors.Is(err, net.ErrClosed) {
		h.setError("stopped answering the public address: %v", err)
	}
}

// whyNotPublic turns the library's refusal into the word the server shows
// its owner something for.
func whyNotPublic(err error) string {
	text := err.Error()
	switch {
	case strings.Contains(text, "HTTPS must be enabled"):
		return "https"
	case strings.Contains(text, "node attribute"):
		return "rules"
	}
	return text
}

// door passes every connection made to ln (on this machine) to the server
// at target on the network.
func (h *helper) door(ln net.Listener, target string) {
	for {
		c, err := ln.Accept()
		if err != nil {
			if !errors.Is(err, net.ErrClosed) {
				h.setError("the door to the server closed: %v", err)
			}
			return
		}
		go func(c net.Conn) {
			defer c.Close()
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			r, err := h.srv.Dial(ctx, "tcp", target)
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
}

func (h *helper) serve(ln net.Listener, handler http.Handler) {
	s := &http.Server{Handler: handler, ReadHeaderTimeout: 20 * time.Second}
	if err := s.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) && !errors.Is(err, net.ErrClosed) {
		h.setError("stopped answering: %v", err)
	}
}

func main() {
	dir := flag.String("dir", "", "the folder this device's state is kept in")
	to := flag.String("to", "127.0.0.1:7979", "the Krevon server on this machine")
	name := flag.String("name", "krevon", "this device's name on the network")
	port := flag.Int("port", 7979, "the port to answer on, on the network")
	control := flag.String("control", "", "another control server's address (Headscale); empty: Tailscale")
	forward := flag.String("forward", "", "a TV: the server on the network (host:port) to open a door to")
	listen := flag.String("listen", "127.0.0.1:0", "a TV: where on this machine the door is")
	public := flag.Bool("public", false, "the server: also answer on the public internet (Tailscale Funnel), for the portal")
	direct := flag.String("direct", "", "the server, run another way: answer the internet at this name of its owner's own (direct.go)")
	directListen := flag.String("direct-listen", ":443", "the Direct address: where on this machine it listens")
	flag.Parse()
	// Tailscale's library can send its own diagnostic logs to Tailscale.
	// This program sends none: it is built without that part
	// (ts_omit_logtail) and says so here as well.
	envknob.SetNoLogsNoSupport()
	if *dir == "" {
		fmt.Fprintln(os.Stderr, "krevon-away: -dir is required")
		os.Exit(2)
	}
	if err := os.MkdirAll(*dir, 0o700); err != nil {
		fmt.Fprintln(os.Stderr, "krevon-away:", err)
		os.Exit(2)
	}
	_ = os.Chmod(*dir, 0o700)
	if *direct != "" {
		// The Direct address: no network is joined (direct.go).
		os.Exit(runDirect(*dir, *to, *direct, *directListen))
	}
	target := &url.URL{Scheme: "http", Host: *to}

	h := &helper{
		port: *port,
		out:  json.NewEncoder(os.Stdout),
		srv: &tsnet.Server{
			Dir:        *dir,
			Hostname:   *name,
			ControlURL: *control,
			AuthKey:    os.Getenv("KREVON_AWAY_AUTHKEY"),
			Logf:       func(string, ...any) {}, // its own chatter: not the server's log
			UserLogf:   func(string, ...any) {},
		},
	}
	defer h.srv.Close()

	// The regular status line: sign-in link, state, addresses.
	closing := make(chan struct{})
	go func() {
		for i := 0; ; i++ {
			select {
			case <-closing:
				return
			default:
			}
			h.say(i%5 == 0)
			time.Sleep(2 * time.Second)
		}
	}()

	// Commands from the server.
	done := make(chan string, 1)
	go func() {
		in := bufio.NewScanner(os.Stdin)
		for in.Scan() {
			switch strings.TrimSpace(in.Text()) {
			case "logout":
				done <- "logout"
				return
			case "quit":
				done <- "quit"
				return
			}
		}
		done <- "quit" // the server went away: so does this
	}()
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)

	// Join (this waits for the owner to sign in the first time), then answer.
	go func() {
		if _, err := h.srv.Up(context.Background()); err != nil {
			h.setError("couldn't join the network: %v", err)
			return
		}
		if *forward != "" {
			// A TV: a door on this machine to the server, nothing answered
			// on the network.
			host, _, err := net.SplitHostPort(*listen)
			if err != nil || (host != "127.0.0.1" && host != "localhost") {
				h.setError("the door can only be on this machine (127.0.0.1)")
				return
			}
			ln, err := net.Listen("tcp", *listen)
			if err != nil {
				h.setError("couldn't open the door to the server: %v", err)
				return
			}
			h.mu.Lock()
			h.forward = ln.Addr().String()
			h.mu.Unlock()
			go h.door(ln, *forward)
			h.say(true)
			return
		}
		plain, err := h.srv.Listen("tcp", fmt.Sprintf(":%d", *port))
		if err != nil {
			h.setError("couldn't listen on the network: %v", err)
			return
		}
		go h.serve(plain, h.proxy(target, "http"))
		h.say(true)
		// https://<name> as well, where the tailnet gives out certificates.
		// Looked for again every while: an owner who turns certificates
		// on later gets the https address without starting this again.
		// And the public address, when its owner asked for it (-public):
		// tried until the network allows it, saying why not meanwhile.
		secureUp, publicUp := false, false
		if *public {
			h.mu.Lock()
			h.public = "starting"
			h.mu.Unlock()
		}
		for {
			if !secureUp && len(h.srv.CertDomains()) > 0 {
				if lc, err := h.srv.LocalClient(); err == nil {
					if secure, err := h.srv.Listen("tcp", ":443"); err == nil {
						tl := tls.NewListener(secure, &tls.Config{GetCertificate: lc.GetCertificate})
						h.mu.Lock()
						h.https = true
						h.mu.Unlock()
						go h.serve(tl, h.proxy(target, "https"))
						secureUp = true
						h.say(true)
					}
				}
			}
			if *public && !publicUp {
				// Only what comes from the internet: the network's own
				// devices keep the listener above.
				ln, err := h.srv.ListenFunnel("tcp", ":443", tsnet.FunnelOnly())
				h.mu.Lock()
				if err == nil {
					h.public = "on"
				} else {
					h.public = whyNotPublic(err)
				}
				h.mu.Unlock()
				if err == nil {
					publicUp = true
					go h.servePublic(ln, h.publicProxy(target))
				}
				h.say(true)
			}
			if secureUp && (publicUp || !*public) {
				return
			}
			wait := time.Minute
			if *public && !publicUp {
				wait = 20 * time.Second
			}
			select {
			case <-closing:
				return
			case <-time.After(wait):
			}
		}
	}()

	var why string
	select {
	case why = <-done:
	case <-sig:
		why = "quit"
	}
	close(closing)
	last := "Stopped"
	if why == "logout" {
		if lc, err := h.srv.LocalClient(); err == nil {
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			if err := lc.Logout(ctx); err == nil {
				last = "LoggedOut"
			}
			cancel()
		}
	}
	h.mu.Lock()
	_ = h.out.Encode(status{State: last, Port: h.port, Version: version})
	h.mu.Unlock()
}
