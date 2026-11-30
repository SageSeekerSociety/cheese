package auth

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
)

// A server that says the machine keeps its token is believed only by a
// connector that sent one: a login never ends approved with no working token.
func TestAKeptTokenIsTheOneTheConnectorSent(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/auth/device/start" {
			fmt.Fprint(w, `{"device_code":"one","approve_url":"https://example.test/approve","interval":1}`)
			return
		}
		fmt.Fprint(w, `{"status":"approved","token_kept":true,"device_id":"computer"}`)
	}))
	defer server.Close()
	ctx := context.Background()

	kept, err := Login(ctx, server.URL, "held", func(string) {})
	if err != nil || kept.Token != "held" || kept.DeviceID != "computer" {
		t.Fatalf("the held token was not kept: %+v, %v", kept, err)
	}
	if none, err := Login(ctx, server.URL, "", func(string) {}); err == nil {
		t.Fatalf("approved with no token to dial with: %+v", none)
	}
}

// Only the server's own "enrolled": false says a computer holds subscription
// logins only; a server built before it said so is taken as before.
func TestOnlyTheServerSaysAComputerIsNotEnrolled(t *testing.T) {
	for answer, want := range map[string]bool{
		`{"device_id":"d","name":"n","enrolled":false}`: true,
		`{"device_id":"d","name":"n","enrolled":true}`:  false,
		`{"device_id":"d","name":"n"}`:                  false,
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			fmt.Fprint(w, answer)
		}))
		if got := Unenrolled(context.Background(), server.URL, "held"); got != want {
			t.Errorf("%s: unenrolled %v, want %v", answer, got, want)
		}
		server.Close()
	}
}
