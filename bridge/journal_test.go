package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/wyw-ai/loom-core/storage"
	"github.com/wyw-ai/loom-core/transport"
	"github.com/wyw-ai/loom-core/wire"
)

const testSite = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

func fixture(t *testing.T) *relay {
	t.Helper()
	r, err := topology(testSite, "a,b", strings.Repeat("62", 32), nil)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func TestTopology(t *testing.T) {
	r := fixture(t)
	if len(r.streams) != 5 || len(r.destinations) != 4 || r.channel() != "loom_devops_"+"aaaaaaaaaaaa4aaa8aaaaaaaaaaaaaaa" {
		t.Fatal("unexpected site bindings")
	}
	for _, bad := range []string{"", "a,", "A", "a,a", "a:a"} {
		if _, err := topology(testSite, bad, strings.Repeat("62", 32), nil); err == nil {
			t.Fatalf("accepted node %q", bad)
		}
	}
}

func TestStepAndReceipt(t *testing.T) {
	r := fixture(t)
	created := time.Date(2026, 12, 26, 10, 12, 13, 4000, time.FixedZone("test", 8*3600))
	m := message{id: "cmd", kind: "command", sender: "manager", recipient: "executor-b", request: "request", created: created,
		payload: []byte(`{"operation_id":"test", "target":"b","artifact":"123"}`)}
	cmd, raw, err := r.envelope(m)
	if err != nil || cmd.RoutingKey != "executor-b" || cmd.RequestID != "request" || !cmd.Deadline.Equal(created.Add(10*time.Minute)) {
		t.Fatalf("bad command: %v", err)
	}
	m.raw = raw
	_, again, err := r.envelope(m)
	if err != nil || !bytes.Equal(again, raw) {
		t.Fatal("replay changed envelope")
	}
	m.payload = []byte(`{"operation_id":"changed"}`)
	if _, _, err = r.envelope(m); !errors.Is(err, errBinding) {
		t.Fatal("rebound original message")
	}
	m = message{id: "result", kind: "receipt", sender: "executor-b", recipient: "manager", request: "request", created: created,
		payload: []byte(`{"status":"succeeded"}`)}
	reply, rawReply, err := r.envelope(m)
	if err != nil || reply.RequestID != cmd.RequestID || reply.Seq != 1 || reply.Status != "succeeded" || reply.Type != cmd.Type || reply.Route() != cmd.Route().Reverse() {
		t.Fatal("bad receipt")
	}
	// Exercise the actual Core request journal and reverse-path checks.
	ctx := context.Background()
	st, err := storage.Open(ctx, ":memory:", "test")
	if err != nil {
		t.Fatal(err)
	}
	defer st.DB.Close()
	tx, err := st.DB.BeginTx(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer tx.Rollback()
	if err = st.Issue(ctx, tx, cmd); err != nil {
		t.Fatal(err)
	}
	if err = tx.Commit(); err != nil {
		t.Fatal(err)
	}
	out, err := st.Next(ctx, cmd.To)
	if err != nil || out.Data != string(raw) {
		t.Fatalf("Core outbox changed original bytes: %v", err)
	}
	if err = st.Sent(ctx, out); err != nil {
		t.Fatal(err)
	}
	m.sender = "executor-a"
	wrong, b, _ := r.envelope(m)
	if err = st.RecordReceipt(ctx, wrong, b); !errors.Is(err, storage.ErrUnexpectedReceipt) {
		t.Fatal("accepted wrong executor")
	}
	for range 2 {
		if err = st.RecordReceipt(ctx, reply, rawReply); err != nil {
			t.Fatal(err)
		}
	}
	previous, err := st.Response(ctx, cmd)
	if err != nil || previous.MessageID != reply.MessageID {
		t.Fatal("lost receipt")
	}
}

func TestFactBinding(t *testing.T) {
	r := fixture(t)
	m := message{id: "event-test", kind: "event", created: time.Now(), sender: "manager", recipient: "observer", request: "tracked-in-business-table",
		payload: []byte(`{"operation_id":"op1","status":"queued"}`)}
	e, raw, err := r.envelope(m)
	if err != nil || e.Event.ID != m.id || len(e.Subscriptions) != 1 || e.RequestID != "" {
		t.Fatal("bad event")
	}
	if bytes.Contains(raw, []byte(m.request)) {
		t.Fatal("event leaked tracking field")
	}
	key := r.streams[e.Route()].Secret
	if _, err := wire.Verify(key, raw, wire.Sign(key, raw), e.Route()); err != nil {
		t.Fatal(err)
	}
	m.recipient = "executor-b"
	if _, _, err = r.envelope(m); !errors.Is(err, errBinding) {
		t.Fatal("published event on command stream")
	}
}

func TestInvalidDelivery(t *testing.T) {
	r := fixture(t)
	ctx := context.Background()
	st, err := storage.Open(ctx, ":memory:", "test")
	if err != nil {
		t.Fatal(err)
	}
	defer st.DB.Close()
	r.store = st
	route := wire.Route{Realm: "devops-" + r.site, From: "manager", To: "executor-a"}
	d := transport.Delivery{ID: "1-2", Invalid: errors.New("untrusted"), Raw: json.RawMessage(`{"bad":1}`)}
	if err = r.accept(ctx, route, d); err != nil {
		t.Fatal(err)
	}
	if err = st.DB.Close(); err != nil {
		t.Fatal(err)
	}
	if err = r.accept(ctx, route, d); err == nil {
		t.Fatal("acknowledged after quarantine failure")
	}
}
