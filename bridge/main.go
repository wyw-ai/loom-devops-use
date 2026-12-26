// loom-devops-bus is the host's private relay between the Python transaction
// journal and Loom Core. It has no management API and performs no deployments.
package main

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	"github.com/wyw-ai/loom-core/storage"
	"github.com/wyw-ai/loom-core/transport"
	"github.com/wyw-ai/loom-core/wire"
)

type relay struct {
	site, instance string
	store          *storage.Store
	streams        map[wire.Route]transport.Stream
	kinds          map[wire.Route]string
	destinations   map[string]chan struct{}
}

func topology(site, nodes, key string, client *redis.Client) (*relay, error) {
	id, err := uuid.Parse(site)
	secret, bad := hex.DecodeString(key)
	if err != nil || id.String() != site || id == uuid.Nil || bad != nil || len(secret) != 32 {
		return nil, errors.New("invalid DevOps site or stream binding")
	}
	r := &relay{
		site: site, instance: rand.Text(), streams: make(map[wire.Route]transport.Stream),
		kinds: make(map[wire.Route]string), destinations: make(map[string]chan struct{}),
	}
	add := func(src, dst, kind string) bool {
		route := wire.Route{Realm: "devops-" + site, From: src, To: dst}
		if !route.Valid() || r.kinds[route] != "" {
			return false
		}
		r.streams[route] = transport.Stream{Client: client, Route: route, Secret: secret}
		r.kinds[route] = kind
		r.destinations[dst] = make(chan struct{}, 1)
		return true
	}
	add("manager", "observer", "event")
	for _, node := range strings.Split(nodes, ",") {
		name := "executor-" + node
		if !wire.RoutePart(node) || !add("manager", name, "command") || !add(name, "manager", "receipt") {
			return nil, errors.New("invalid DevOps bus topology")
		}
	}
	return r, nil
}

// Limit output to a single diagnostic per interval across all directions.
// Redis connection errors may include connection details, so never echo them.
type diagnostics struct {
	mu   sync.Mutex
	next time.Time
}

func (l *diagnostics) warn(stage string, err error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if time.Now().Before(l.next) {
		return
	}
	l.next = time.Now().Add(5 * time.Second)
	if err == nil {
		log.Printf("%s interrupted, retrying", stage)
		return
	}
	log.Printf("%s interrupted (%T), retrying", stage, err)
}

func (l *diagnostics) Printf(_ context.Context, _ string, _ ...interface{}) {
	l.warn("Redis transport", nil)
}

var reports diagnostics

func pause(ctx context.Context, delay time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(delay):
	}
}

// A consumer name belongs to this process only. Pending deliveries are
// reclaimed by any survivor after one second. XACK follows a successful commit.
func (r *relay) consume(ctx context.Context, s transport.Stream) {
	for ctx.Err() == nil {
		err := s.Receive(ctx, r.instance, time.Second, func(ctx context.Context, d transport.Delivery) error {
			timeout, cancel := context.WithTimeout(ctx, 5*time.Second)
			defer cancel()
			return r.accept(timeout, s.Route, d)
		})
		if err != nil && ctx.Err() == nil {
			reports.warn("Redis stream", err)
			pause(ctx, time.Second)
		}
	}
}

func (r *relay) send(ctx context.Context, to string) error {
	item, err := r.store.Next(ctx, to)
	if err != nil {
		return err
	}
	var e wire.Envelope
	if err = json.Unmarshal([]byte(item.Data), &e); err != nil {
		return err
	}
	stream, ok := r.streams[e.Route()]
	if !ok || e.To != to || r.kinds[e.Route()] != e.Kind {
		return errors.New("unexpected outbound route")
	}
	// No SQL transaction over network I/O. Core retains the claim on crash.
	if err = stream.SendRaw(ctx, []byte(item.Data)); err != nil {
		return err
	}
	// Mark the transport attempt before acknowledging Core. If the stream is
	// later lost, the missing site inbox record triggers replay of identical bytes.
	res, err := r.store.DB.ExecContext(ctx, `UPDATE loom_devops.bus_outbox SET sent_at=clock_timestamp()
    WHERE site_id=$1 AND id=$2 AND raw=$3`, r.site, e.MessageID, []byte(item.Data))
	if err != nil {
		return err
	}
	if n, err := res.RowsAffected(); err != nil || n != 1 {
		return errors.New("outbound identity changed")
	}
	return r.store.Sent(ctx, item)
}

// Each peer has its own send budget. An unreachable route must never block
// staging or hold up delivery to a recovering peer. Local wakeups are hints;
// the timer picks up abandoned Core claims from other replicas as well.
func (r *relay) publish(ctx context.Context, to string, wake <-chan struct{}) {
	for ctx.Err() == nil {
		attempt, cancel := context.WithTimeout(ctx, 3*time.Second)
		err := r.send(attempt, to)
		cancel()
		switch {
		case err == nil || ctx.Err() != nil:
		case errors.Is(err, sql.ErrNoRows):
			select {
			case <-wake:
			case <-time.After(400 * time.Millisecond):
			case <-ctx.Done():
			}
		default:
			reports.warn("outbound delivery", err)
			pause(ctx, 500*time.Millisecond)
		}
	}
}

func (r *relay) run(ctx context.Context) {
	var wg sync.WaitGroup
	defer wg.Wait()
	for _, s := range r.streams {
		wg.Go(func() { r.consume(ctx, s) })
	}
	for to, wake := range r.destinations {
		wg.Go(func() { r.publish(ctx, to, wake) })
	}
	for ctx.Err() == nil {
		dest, err := r.stage(ctx)
		switch {
		case ctx.Err() != nil:
			return
		case err != nil:
			reports.warn("site journal", err)
			pause(ctx, 250*time.Millisecond)
		case dest == "":
			pause(ctx, 125*time.Millisecond)
		default:
			select {
			case r.destinations[dest] <- struct{}{}:
			default:
			}
		}
	}
}

func streamClient(address string) (*redis.Client, error) {
	opt, err := redis.ParseURL(address)
	if err != nil {
		return nil, err
	}
	// The durable Core outbox owns retries. A hidden XADD retry could repeat
	// a successful write after its reply was lost. Bound every connection
	// attempt well below the Core five-second sending lease.
	opt.MaxRetries = -1
	opt.DialerRetries = 1
	opt.ContextTimeoutEnabled = true
	opt.DialTimeout = time.Second
	opt.WriteTimeout = time.Second
	opt.ReadTimeout = 2 * time.Second
	opt.PoolTimeout = time.Second
	return redis.NewClient(opt), nil
}

func start(ctx context.Context) error {
	address := os.Getenv("LOOM_BUS_PG")
	if !strings.HasPrefix(address, "postgres://") && !strings.HasPrefix(address, "postgresql://") {
		return errors.New("PostgreSQL required")
	}
	redis.SetLogger(&reports)
	client, err := streamClient(os.Getenv("LOOM_BUS_REDIS"))
	if err != nil {
		return err
	}
	defer client.Close()
	r, err := topology(os.Getenv("LOOM_BUS_SITE"), os.Getenv("LOOM_BUS_NODES"), os.Getenv("LOOM_BUS_KEY"), client)
	if err != nil {
		return err
	}
	for ctx.Err() == nil {
		attempt, cancel := context.WithTimeout(ctx, 5*time.Second)
		r.store, err = storage.Open(attempt, address, "devops-"+r.site)
		cancel()
		if err == nil {
			break
		}
		reports.warn("Core journal", err)
		pause(ctx, time.Second)
	}
	if r.store == nil {
		return nil
	}
	defer r.store.DB.Close()
	r.store.DB.SetMaxOpenConns(6)
	r.store.DB.SetMaxIdleConns(3)
	log.Printf("DevOps Loom Core relay ready, %d paired streams", len(r.streams))
	r.run(ctx)
	return nil
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := start(ctx); err != nil {
		// Do not log database addresses, key material, payloads or credentials.
		fmt.Fprintln(os.Stderr, "invalid Loom Core relay configuration")
		os.Exit(1)
	}
}

func (r *relay) channel() string { return "loom_devops_" + strings.ReplaceAll(r.site, "-", "") }
