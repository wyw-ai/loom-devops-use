package main

import (
	"context"
	"database/sql"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/wyw-ai/loom-core/storage"
	"github.com/wyw-ai/loom-core/transport"
	"github.com/wyw-ai/loom-core/wire"
)

// Use an isolated disposable PG database initialized by manager.fabric,
// containing the empty test site defined in journal_test.go.
func TestInterruptedTransportAck(t *testing.T) {
	pg := os.Getenv("LOOM_DEVOPS_BRIDGE_TEST_PG")
	if pg == "" {
		t.Skip("requires disposable PostgreSQL test site")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	one, two := fixture(t), fixture(t)
	for _, r := range []*relay{one, two} {
		st, err := storage.Open(ctx, pg, "devops-"+testSite)
		if err != nil {
			t.Fatal(err)
		}
		defer st.DB.Close()
		r.store = st
	}
	query := func(stmt string, args ...any) {
		if _, err := one.store.DB.ExecContext(ctx, stmt, args...); err != nil {
			t.Fatal(err)
		}
	}
	query(`INSERT INTO loom_devops.bus_outbox(site_id,id,sender,recipient,kind,request_id,payload)
  VALUES($1,'m','manager','executor-a','command','q','{"target":"a"}')`, testSite)
	stage := func(r *relay) {
		t.Helper()
		to, err := r.stage(ctx)
		if err != nil || to != "executor-a" {
			t.Fatalf("expected eligible command: %v %s", err, to)
		}
	}
	stage(one)
	pending, err := one.store.Next(ctx, "executor-a")
	if err != nil {
		t.Fatal(err)
	}
	// The first sender completed XADD and paused before Core.Sent. A Redis
	// restart erased the stream before any receiver saw the message.
	query(`UPDATE loom_devops.bus_outbox SET sent_at=now()-interval '4 seconds',
      retry_at=now()-interval '2 seconds' WHERE site_id=$1 AND id='m'`, testSite)
	stage(two) // pending Core row still exists; Issue is a no-op
	if err = one.store.Sent(ctx, pending); err != nil {
		t.Fatal(err)
	}
	if _, err = two.store.Next(ctx, "executor-a"); !errors.Is(err, sql.ErrNoRows) {
		t.Fatalf("unexpected pending claim: %v", err)
	}
	// Skip ahead one retry interval, preserving NULL to expose a lost marker.
	query(`UPDATE loom_devops.bus_outbox SET retry_at=retry_at-interval '4 seconds'
    WHERE site_id=$1 AND id='m' AND sent_at IS NOT NULL`, testSite)
	stage(two)
	retry, err := two.store.Next(ctx, "executor-a")
	if err != nil || retry.Data != pending.Data || retry.ID != pending.ID {
		t.Fatalf("lost command or changed identity: %v", err)
	}
	route := wire.Route{Realm: "devops-" + testSite, From: "manager", To: "executor-a"}
	e, err := wire.Decode([]byte(retry.Data), route)
	if err != nil {
		t.Fatal(err)
	}
	delivery := transport.Delivery{ID: "1-0", Raw: []byte(retry.Data), Envelope: e}
	for _, r := range []*relay{one, two} {
		if err = r.accept(ctx, route, delivery); err != nil {
			t.Fatal(err)
		}
	}
	if err = two.store.Sent(ctx, retry); err != nil {
		t.Fatal(err)
	}
	query(`UPDATE loom_devops.bus_outbox SET retry_at=now()-interval '4 seconds' WHERE site_id=$1 AND id='m'`, testSite)
	if to, err := one.stage(ctx); err != nil || to != "" {
		t.Fatalf("already accepted command rescheduled: %v %s", err, to)
	}
	var count int
	err = one.store.DB.QueryRowContext(ctx, `SELECT count(*) FROM loom_devops.bus_inbox WHERE site_id=$1 AND id='m'`, testSite).Scan(&count)
	if err != nil || count != 1 {
		t.Fatalf("expected single inbox record: %v %d", err, count)
	}
}
