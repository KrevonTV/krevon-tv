// The Direct address: the server answering the internet at a name of its
// owner's own, for watching in a browser away from home with nothing
// installed and no Tailscale.
//
//	krevon-away -dir <folder> -direct tv.example.com [-direct-listen :443] [-to 127.0.0.1:7979]
//
// This is the same program run another way: it joins no network. It
// listens on a port of this machine (the owner's router sends the
// internet's port 443 to it), gets a certificate for the name from Let's
// Encrypt and renews it by itself, and passes every request to the server
// on this machine, marked as having come in this way (X-Krevon-Direct).
// The server treats whoever comes in at this address as someone who
// watches: the portal's watching side and what plays, nothing that looks
// after the server.
//
// The certificate is proved over the same port (TLS-ALPN-01), so port 80
// is not needed. It is kept in <folder>/certificates and renewed about a
// month before it runs out. Switching the Direct address on is agreeing to
// Let's Encrypt's terms for a certificate.
//
// Like the other way of running, it says how it is doing on standard
// output, one line of JSON at a time, and stops when its standard input
// closes or says "quit".
package main

import (
	"bufio"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/crypto/acme"
	"golang.org/x/crypto/acme/autocert"
)

// directHeader marks a request that came in at the Direct address. Only
// this program sets it.
const directHeader = "X-Krevon-Direct"

type directStatus struct {
	State string `json:"state"` // Starting, Running, Stopped
	// "on": answering with its certificate. Else why not yet, in words
	// the card can show.
	Direct  string `json:"direct"`
	Address string `json:"address"` // https://<name>
	Listen  string `json:"listen"`  // where on this machine it listens
	Error   string `json:"error"`
	Version string `json:"version"`
}

var directName = regexp.MustCompile(`^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$`)

// whyNoCertificate turns Let's Encrypt's answer into what to do about it.
func whyNoCertificate(domain string, err error) string {
	text := strings.ToLower(err.Error())
	switch {
	case strings.Contains(text, "nxdomain") || strings.Contains(text, "no valid a records") ||
		strings.Contains(text, "no valid aaaa") || strings.Contains(text, "dns problem") ||
		strings.Contains(text, "no such host"):
		return "The name " + domain + " doesn't point anywhere yet. Add a record for it, at whoever looks " +
			"after your domain, that points at your home's address."
	case strings.Contains(text, "ratelimited") || strings.Contains(text, "too many"):
		return "Let's Encrypt has asked to wait before trying again (too many tries for " + domain +
			"). It is tried again by itself."
	case strings.Contains(text, "no viable challenge") || // its one check was tried and failed
		strings.Contains(text, "connection refused") || strings.Contains(text, "timeout") ||
		strings.Contains(text, "connection reset") || strings.Contains(text, "unauthorized") ||
		strings.Contains(text, "tls: ") || strings.Contains(text, "connection"):
		return "Let's Encrypt couldn't reach this server at " + domain + " on port 443. Check that the name " +
			"points at your home's address and that your router sends port 443 to this server."
	}
	msg := err.Error()
	if len(msg) > 200 {
		msg = msg[:200]
	}
	return "The certificate for " + domain + " couldn't be got yet: " + msg
}

// asABrowserAsks is the question the helper puts to its own certificate
// keeper when it fetches the certificate ahead of the first visitor: the
// one a browser of today puts. The keeper holds a certificate per kind of
// key, and gives a visitor that can use the newer kind (ECDSA: every
// browser) that one. Asked with nothing said, it fetched the older kind
// (RSA), the card said "on", and the first real visitor then had to wait
// for a second certificate, or was turned away while Let's Encrypt was
// asking for patience. Found on the first real use, 2026-12-13.
func asABrowserAsks(domain string) *tls.ClientHelloInfo {
	return &tls.ClientHelloInfo{
		ServerName:        domain,
		CipherSuites:      []uint16{tls.TLS_AES_128_GCM_SHA256, tls.TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256},
		SupportedCurves:   []tls.CurveID{tls.X25519, tls.CurveP256},
		SignatureSchemes:  []tls.SignatureScheme{tls.ECDSAWithP256AndSHA256, tls.PSSWithSHA256},
		SupportedVersions: []uint16{tls.VersionTLS13, tls.VersionTLS12},
	}
}

// sendsPlainOn is the helper's listener: what arrives is https, and a
// request that arrives plain (a router that sends the internet's port 80
// here too, and a browser given the bare name, which asks plainly first)
// is sent on to https at the name instead of being answered "Client sent
// an HTTP request to an HTTPS server". Nothing plain is ever passed to
// the server, and the name sent on to is the one set here, never one the
// request names. Found on the first real use, 2026-12-13.
type sendsPlainOn struct {
	net.Listener
	domain string
}

func (l *sendsPlainOn) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return &firstLook{Conn: c, domain: l.domain}, nil
}

// firstLook reads a connection's first bytes itself (when they are first
// asked for: never while others wait to be accepted) and gives them on
// unchanged unless they are the start of a plain request.
type firstLook struct {
	net.Conn
	domain string
	looked bool
	held   []byte
}

var plainMethods = []string{"GET ", "HEAD ", "POST ", "PUT ", "DELETE ", "OPTIONS ", "PATCH "}

// plainPath is the path of a plain request's first line, "/" when it
// has none that can be sent on as it is.
func plainPath(first string) string {
	if i := strings.IndexAny(first, "\r\n"); i >= 0 {
		first = first[:i]
	}
	parts := strings.Split(first, " ")
	if len(parts) < 2 || !strings.HasPrefix(parts[1], "/") || strings.HasPrefix(parts[1], "//") ||
		len(parts[1]) > 1024 || strings.ContainsAny(parts[1], "\\\"<>") {
		return "/"
	}
	for _, r := range parts[1] {
		if r < 0x21 || r > 0x7e {
			return "/"
		}
	}
	return parts[1]
}

func (c *firstLook) Read(p []byte) (int, error) {
	if !c.looked {
		c.looked = true
		buf := make([]byte, 2048)
		n, err := c.Conn.Read(buf)
		if n == 0 {
			return 0, err
		}
		first := string(buf[:n])
		for _, m := range plainMethods {
			if strings.HasPrefix(first, m) {
				_ = c.Conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
				_, _ = c.Conn.Write([]byte("HTTP/1.1 301 Moved Permanently\r\nLocation: https://" + c.domain +
					plainPath(first) + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"))
				_ = c.Conn.Close()
				return 0, net.ErrClosed
			}
		}
		c.held = buf[:n]
	}
	if len(c.held) > 0 {
		n := copy(p, c.held)
		c.held = c.held[n:]
		return n, nil
	}
	return c.Conn.Read(p)
}

// directProxy passes a request from the Direct address to the server,
// marked as one, with the visitor's own address as where it came from.
func directProxy(target *url.URL) http.Handler {
	return &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			for _, name := range forwardHeaders {
				r.Out.Header.Del(name)
			}
			r.Out.Header.Del(directHeader)
			r.SetURL(target)
			r.Out.Host = r.In.Host // the name it was asked at, for the server's own checks
			r.SetXForwarded()      // the visitor's address, from the connection itself
			r.Out.Header.Set("X-Forwarded-Proto", "https")
			r.Out.Header.Set(directHeader, "1")
		},
		// A browser that has been here once asks by https from then on,
		// whatever is typed (for half a year, this name alone).
		ModifyResponse: func(resp *http.Response) error {
			resp.Header.Set("Strict-Transport-Security", "max-age=15552000")
			return nil
		},
		FlushInterval: -1, // streams go out as they come
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, err error) {
			http.Error(w, "The Krevon server isn't answering.", http.StatusBadGateway)
		},
	}
}

// ownCertificate makes a certificate nobody vouches for, for a test run
// on one machine (KREVON_DIRECT_OWN_CERTIFICATE=1): no certificate is
// asked of anyone.
func ownCertificate(domain string) (tls.Certificate, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, err
	}
	serial, _ := rand.Int(rand.Reader, big.NewInt(1<<62))
	tmpl := &x509.Certificate{
		SerialNumber: serial,
		Subject:      pkix.Name{CommonName: domain},
		DNSNames:     []string{domain},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(24 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		return tls.Certificate{}, err
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}, nil
}

func runDirect(dir, to, domain, listen string) int {
	domain = strings.ToLower(strings.TrimSpace(domain))
	out := json.NewEncoder(os.Stdout)
	var mu sync.Mutex
	st := directStatus{State: "Starting", Direct: "starting", Address: "https://" + domain,
		Listen: listen, Version: version}
	last := ""
	say := func(force bool) {
		mu.Lock()
		defer mu.Unlock()
		line, _ := json.Marshal(st)
		if !force && string(line) == last {
			return
		}
		last = string(line)
		_ = out.Encode(st)
	}
	fail := func(format string, args ...any) int {
		mu.Lock()
		st.State, st.Direct, st.Error = "Stopped", "", fmt.Sprintf(format, args...)
		mu.Unlock()
		say(true)
		return 1
	}
	if !directName.MatchString(domain) {
		return fail("%q isn't a name the Direct address can use: it needs a name of your own, like tv.example.com", domain)
	}
	cache := filepath.Join(dir, "certificates")
	if err := os.MkdirAll(cache, 0o700); err != nil {
		return fail("couldn't make the folder for the certificate: %v", err)
	}
	_ = os.Chmod(cache, 0o700)

	target := &url.URL{Scheme: "http", Host: to}
	var tlsConf *tls.Config
	var manager *autocert.Manager
	if os.Getenv("KREVON_DIRECT_OWN_CERTIFICATE") == "1" {
		cert, err := ownCertificate(domain)
		if err != nil {
			return fail("couldn't make a test certificate: %v", err)
		}
		tlsConf = &tls.Config{Certificates: []tls.Certificate{cert}}
	} else {
		manager = &autocert.Manager{
			Prompt:     autocert.AcceptTOS,
			Cache:      autocert.DirCache(cache),
			HostPolicy: autocert.HostWhitelist(domain),
		}
		if where := os.Getenv("KREVON_DIRECT_ACME"); where != "" {
			manager.Client = &acme.Client{DirectoryURL: where} // another certificate authority (a test one)
		}
		tlsConf = manager.TLSConfig()
	}
	tlsConf.MinVersion = tls.VersionTLS12

	plain, err := net.Listen("tcp", listen)
	if err != nil {
		return fail("couldn't listen on %s: %v", listen, err)
	}
	ln := &sendsPlainOn{Listener: plain, domain: domain}
	server := &http.Server{
		Handler:           directProxy(target),
		TLSConfig:         tlsConf,
		ReadHeaderTimeout: 20 * time.Second,
		IdleTimeout:       2 * time.Minute,
		// A plain request sent on to https, a scanner that hangs up, a
		// stranger with no name: each is a "TLS handshake error" line
		// from the library, hundreds a day at an address the internet
		// reaches. None is this program's to report.
		ErrorLog: log.New(io.Discard, "", 0),
	}
	go func() { _ = server.ServeTLS(ln, "", "") }()
	mu.Lock()
	st.State = "Running"
	mu.Unlock()

	closing := make(chan struct{})
	// The certificate: asked for at once (not at the first visitor), and
	// looked at again every while; its renewal is the library's own.
	go func() {
		for {
			word := "on"
			if manager != nil {
				_, err := manager.GetCertificate(asABrowserAsks(domain))
				if err != nil {
					word = whyNoCertificate(domain, err)
				}
			}
			mu.Lock()
			st.Direct = word
			mu.Unlock()
			say(true)
			wait := 6 * time.Hour
			if word != "on" {
				wait = 15 * time.Minute // Let's Encrypt allows only a few failed tries an hour
			}
			select {
			case <-closing:
				return
			case <-time.After(wait):
			}
		}
	}()
	// The regular line that tells the server this is alive.
	go func() {
		for i := 0; ; i++ {
			select {
			case <-closing:
				return
			default:
			}
			say(i%5 == 0)
			time.Sleep(2 * time.Second)
		}
	}()

	done := make(chan struct{}, 1)
	go func() {
		in := bufio.NewScanner(os.Stdin)
		for in.Scan() {
			if w := strings.TrimSpace(in.Text()); w == "quit" || w == "logout" {
				break
			}
		}
		done <- struct{}{} // told to stop, or the server went away: so does this
	}()
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	select {
	case <-done:
	case <-sig:
	}
	close(closing)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	_ = server.Shutdown(ctx)
	cancel()
	mu.Lock()
	st.State, st.Direct = "Stopped", ""
	mu.Unlock()
	say(true)
	return 0
}
