// Package auth implements the client half of the device login flow: this machine
// asks the server to start an authorization, shows the user a link to open, and
// polls until a human approves it — at which point the server hands back a
// durable credential representing this device. How the user actually
// authenticates on that link is entirely the server's business; the client only
// starts, waits, and stores the result.
package auth

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

// machineName is a friendly default label for THIS machine. On a Mac that is the
// name its owner sees in System Settings ("Xiaoming's MacBook Air"), not the
// hostname derived from it; elsewhere the hostname with a trailing ".local"
// (Bonjour) trimmed. The CLI runs on the box being enrolled, so it is the only
// party that knows either (the approving browser may be on a different
// machine). Empty if the OS won't say; the server then falls back to a
// generated name, and the human can rename on the approval page.
func machineName() string {
	if runtime.GOOS == "darwin" {
		if out, err := exec.Command("/usr/sbin/scutil", "--get", "ComputerName").Output(); err == nil {
			if name := strings.TrimSpace(string(out)); name != "" {
				return name
			}
		}
	}
	h, err := os.Hostname()
	if err != nil {
		return ""
	}
	return strings.TrimSuffix(strings.TrimSpace(h), ".local")
}

// Start asks the server to begin a device authorization. deviceName is the
// human label proposed for this machine (may be empty).
type startResp struct {
	DeviceCode string `json:"device_code"`
	ApproveURL string `json:"approve_url"`
	Interval   int    `json:"interval"`
}

// pollResp is the answer to one poll: pending until a human approves, then the
// durable token and the server-assigned device id. A machine enrolled on the
// connection it already had is answered TokenKept and no token: it goes on
// dialling with the one it holds.
type pollResp struct {
	Status    string `json:"status"` // "pending" | "approved" | "denied"
	Token     string `json:"token"`
	TokenKept bool   `json:"token_kept"`
	DeviceID  string `json:"device_id"`
}

// Result is what a completed login yields.
type Result struct {
	Token    string
	DeviceID string
}

// Login runs the full device flow against base. It calls show(approveURL) once
// the link is known, then blocks polling until approval, denial, or ctx ends.
//
// held is the token this profile already holds for base, or "". A computer
// connected only for subscription logins is enrolled on that connection: the
// server keeps its id and token, and the result carries the same token back.
// For any other token the server enrolls a new machine and hands out a new
// one, as it does without.
func Login(ctx context.Context, base, held string, show func(approveURL string)) (*Result, error) {
	base = strings.TrimRight(base, "/")
	var sr startResp
	start := map[string]string{"device_name": machineName()}
	if err := postJSON(ctx, base+"/auth/device/start", held, start, &sr); err != nil {
		return nil, fmt.Errorf("auth: start: %w", err)
	}
	if sr.DeviceCode == "" || sr.ApproveURL == "" {
		return nil, fmt.Errorf("auth: server returned an incomplete start response")
	}
	show(sr.ApproveURL)

	interval := time.Duration(sr.Interval) * time.Second
	if interval <= 0 {
		interval = 2 * time.Second
	}
	tick := time.NewTicker(interval)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-tick.C:
			var pr pollResp
			if err := postJSON(ctx, base+"/auth/device/poll", held,
				map[string]string{"device_code": sr.DeviceCode}, &pr); err != nil {
				return nil, fmt.Errorf("auth: poll: %w", err)
			}
			switch pr.Status {
			case "approved":
				if pr.TokenKept && held != "" {
					return &Result{Token: held, DeviceID: pr.DeviceID}, nil
				}
				if pr.Token == "" {
					return nil, fmt.Errorf("auth: approved but no token returned")
				}
				return &Result{Token: pr.Token, DeviceID: pr.DeviceID}, nil
			case "denied":
				return nil, fmt.Errorf("auth: the request was denied")
			}
			// otherwise pending — keep waiting.
		}
	}
}

func newJSONRequest(ctx context.Context, url string, body any) (*http.Request, error) {
	data, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(data))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	return req, nil
}

// postJSON posts body to url, with token as the bearer when it is not "".
func postJSON(ctx context.Context, url, token string, body, out any) error {
	req, err := newJSONRequest(ctx, url, body)
	if err != nil {
		return err
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 != 2 {
		return fmt.Errorf("server returned %s", resp.Status)
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

// Forgotten reports whether the server no longer accepts the device token:
// the machine was unbound, or the token was replaced, after this machine
// stored it, or the platform revoked it (Revoked). Only the server's own
// refusal counts; a server that cannot be reached, or answers anything else,
// says nothing about the token, and the caller goes on as before.
func Forgotten(ctx context.Context, base, token string) bool {
	status, _ := deviceMe(ctx, base, token)
	return status == http.StatusUnauthorized || status == http.StatusGone
}

// Standing is what the server says about a stored token (Enrollment).
type Standing int

const (
	// Unanswered: the server could not be asked, or answered something that
	// says nothing about the token.
	Unanswered Standing = iota
	// Enrolled: the token is an execution machine's, or the server accepts it
	// and does not say whether it is (one built before it said so).
	Enrolled
	// SubscriptionsOnly: the token is a computer's connected only for
	// subscription logins, not yet an execution machine (`"enrolled": false`).
	SubscriptionsOnly
	// Refused: the server no longer accepts the token (Forgotten).
	Refused
)

// Enrollment asks the server (`GET /device/me`) where the token stands.
func Enrollment(ctx context.Context, base, token string) Standing {
	status, body := deviceMe(ctx, base, token)
	switch status {
	case http.StatusUnauthorized, http.StatusGone:
		return Refused
	case http.StatusOK:
		var me struct {
			Enrolled *bool `json:"enrolled"`
		}
		if json.Unmarshal([]byte(body), &me) == nil && me.Enrolled != nil && !*me.Enrolled {
			return SubscriptionsOnly
		}
		return Enrolled
	}
	return Unanswered
}

// Unenrolled reports whether the server accepts the token as a computer
// connected only for subscription logins (SubscriptionsOnly). A server built
// before it said so, one that cannot be reached, or any other answer is not
// that, and the caller goes on as before.
func Unenrolled(ctx context.Context, base, token string) bool {
	return token != "" && Enrollment(ctx, base, token) == SubscriptionsOnly
}

// Revoked reports whether the platform revoked the token on purpose: a
// computer connected only to hold subscription logins, the last of which its
// owner removed. The server says so with 410 and nothing else does; a 401
// (a token it does not know), an error page from something in between, or no
// answer at all is not a revocation, and the connector keeps dialling. A 410
// counts only with the server's own words (RevokedBody), so a proxy's 410 page
// does not take the connector off the machine.
func Revoked(ctx context.Context, base, token string) bool {
	if token == "" {
		return false
	}
	status, body := deviceMe(ctx, base, token)
	return status == http.StatusGone && strings.TrimSpace(body) == RevokedBody
}

// RevokedBody is what the server's 410 says (the backend's `REVOKED_BODY`,
// `app/api/routes/connector/devices.py`).
const RevokedBody = "device credential revoked"

// RevocableHeader is the request header by which a connector asking
// `GET /device/me` says it understands 410 (the backend's
// `REVOCABLE_HEADER`, `app/api/routes/connector/devices.py`).
const RevocableHeader = "X-Cheese-Revocable"

// deviceMe is the status the server answers `GET /device/me` with for token,
// and the start of what it said; 0 when it could not be asked.
func deviceMe(ctx context.Context, base, token string) (int, string) {
	base = strings.TrimRight(base, "/")
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/device/me", nil)
	if err != nil {
		return 0, ""
	}
	req.Header.Set("Authorization", "Bearer "+token)
	// Says this connector tells a revoked credential (410) from an unknown one;
	// a connector built before it is answered 401, which it already reads as
	// a credential to approve again.
	req.Header.Set(RevocableHeader, "1")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return 0, ""
	}
	defer resp.Body.Close()
	// Enough for the whole answer, a machine name of up to 255 characters
	// included (Unenrolled reads it).
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	return resp.StatusCode, string(body)
}
