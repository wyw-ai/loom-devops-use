package main

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"time"

	"github.com/wyw-ai/loom-core/storage"
	"github.com/wyw-ai/loom-core/transport"
	"github.com/wyw-ai/loom-core/wire"
)

type message struct {
	id, sender, recipient, kind, request string
	payload, raw                         []byte
	created                              time.Time
}

func readRow(row *sql.Row) (m message, err error) {
	err = row.Scan(&m.id, &m.sender, &m.recipient, &m.kind, &m.request, &m.payload, &m.created, &m.raw)
	return
}

var errBinding = errors.New("unapproved message or route")

const fields = "id,sender,recipient,kind,COALESCE(request_id,''),payload,created_at,raw"

// Only committed site records define a message. Its source, deadline and body
// are independent of the relay process and of the time of a retry.
func (r *relay) envelope(m message) (wire.Envelope, []byte, error) {
	e := wire.Envelope{
		V: 1, Realm: "devops-" + r.site, From: m.sender, To: m.recipient, Kind: m.kind,
		MessageID: m.id, Type: "devops.step", SchemaVersion: 1, CreatedAt: m.created.UTC(), Payload: m.payload,
	}
	if r.kinds[e.Route()] != e.Kind || e.Kind == "" {
		return e, nil, errBinding
	}
	switch e.Kind {
	case "command":
		deadline := e.CreatedAt.Add(10 * time.Minute)
		e.Deadline = &deadline
		e.RequestID = m.request
		e.RoutingKey = e.To
	case "receipt":
		var p struct {
			Status string `json:"status"`
		}
		if err := json.Unmarshal(e.Payload, &p); err != nil {
			return e, nil, errBinding
		}
		switch p.Status {
		case "succeeded", "failed", "unknown":
			e.RequestID, e.Seq, e.Status = m.request, 1, p.Status
		default:
			return e, nil, errBinding
		}
	case "event":
		e.Type = "devops.operation"
		e.Event = &wire.Ref{Realm: e.Realm, Producer: e.From, ID: e.MessageID}
		e.Subscriptions = []wire.Subscription{{ID: "devops.observer", Revision: "1"}}
	}
	raw, err := json.Marshal(e)
	if err != nil || m.raw != nil && !bytes.Equal(raw, m.raw) {
		return e, nil, errBinding
	}
	checked, err := wire.Decode(raw, e.Route())
	if err != nil {
		return e, nil, errBinding
	}
	return checked, raw, nil
}

// Python's business transaction inserts an outbox row with its operation.
// Lock it until the original bytes and Core outbox are committed together.
// Missing receipts from Redis (including loss of the entire stream) can be
// retried without relying on Redis for durable state.
func (r *relay) stage(ctx context.Context) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	tx, err := r.store.DB.BeginTx(ctx, nil)
	if err != nil {
		return "", err
	}
	defer tx.Rollback()
	m, err := readRow(tx.QueryRowContext(ctx, `SELECT `+fields+` FROM loom_devops.bus_outbox o
    WHERE site_id=$1 AND (retry_at IS NULL OR retry_at<=now())
    AND NOT EXISTS(SELECT 1 FROM loom_devops.bus_inbox i WHERE i.site_id=o.site_id AND i.id=o.id)
    ORDER BY retry_at NULLS FIRST,created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED`, r.site))
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	// Advance the retry clock independently of sent_at. Core can already have
	// a sender between XADD and Sent when this transaction runs. Its enqueue
	// then intentionally does nothing. Clearing sent_at here would lose the
	// only replay trigger if that sender deletes the Core row just afterwards.
	if _, err = tx.ExecContext(ctx, `UPDATE loom_devops.bus_outbox
      SET retry_at=clock_timestamp()+interval '2 seconds' WHERE site_id=$1 AND id=$2`, r.site, m.id); err != nil {
		return "", err
	}
	e, raw, err := r.envelope(m)
	if err == nil {
		if e.Kind == "command" {
			err = r.store.Issue(ctx, tx, e)
		} else {
			err = r.store.Enqueue(ctx, tx, e)
		}
	}
	if errors.Is(err, errBinding) || errors.Is(err, storage.ErrRequestChanged) {
		// A relay with outdated bindings must not monopolize the first row or
		// permanently discard it. A matching replica can retry after the delay.
		if commitErr := tx.Commit(); commitErr != nil {
			return "", commitErr
		}
		return "", err
	}
	if err != nil {
		return "", err
	}
	if m.raw == nil {
		if _, err = tx.ExecContext(ctx, `UPDATE loom_devops.bus_outbox SET raw=$3
      WHERE site_id=$1 AND id=$2`, r.site, e.MessageID, raw); err != nil {
			return "", err
		}
	}
	return m.recipient, tx.Commit()
}

// Invalid stream input is quarantined with a transport reference only. SQL
// failures never acknowledge the message. The Core consumer will reclaim it.
func (r *relay) accept(ctx context.Context, route wire.Route, d transport.Delivery) error {
	var err error
	if d.Invalid != nil || d.Envelope.Route() != route || r.kinds[route] != d.Envelope.Kind {
		err = errBinding
	} else {
		err = r.commit(ctx, d)
	}
	switch {
	case errors.Is(err, errBinding), errors.Is(err, storage.ErrMessageChanged), errors.Is(err, storage.ErrUnexpectedReceipt):
		return r.store.Quarantine(ctx, storage.Digest(route.Key(), d.ID), "untrusted or conflicting DevOps delivery")
	default:
		return err
	}
}

func (r *relay) commit(ctx context.Context, d transport.Delivery) error {
	e := d.Envelope
	// The paired routes serve one site. Match the original immutable message
	// before letting transport data affect the site, including a signed replay.
	m, err := readRow(r.store.DB.QueryRowContext(ctx, `SELECT `+fields+` FROM loom_devops.bus_outbox
     WHERE site_id=$1 AND id=$2`, r.site, e.MessageID))
	if errors.Is(err, sql.ErrNoRows) {
		return errBinding
	}
	if err != nil {
		return err
	}
	if !bytes.Equal(m.raw, d.Raw) {
		return errBinding
	}
	if _, _, err = r.envelope(m); err != nil {
		return err
	}
	if e.Kind == "receipt" {
		// Core validates the original command, its reverse route, sequence and
		// terminal result. RecordReceipt owns its transaction and is replay-safe:
		// an interruption before the business inbox commit leaves Redis unacked.
		if err = r.store.RecordReceipt(ctx, e, d.Raw); err != nil {
			return err
		}
	}
	tx, err := r.store.DB.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if err = r.store.RememberMessage(ctx, tx, e, d.Raw); err != nil {
		return err
	}
	if e.Kind == "event" {
		ref := storage.Digest(e.Event.Realm, e.Event.Producer, e.Event.ID)
		if _, err = r.store.RememberEvent(ctx, tx, e.Subscriptions[0].ID, ref, e.Payload); err != nil {
			return err
		}
	}
	// Copy the approved projection unchanged. Neither incoming headers nor
	// stream fields can add an argument or overwrite a completed job.
	result, err := tx.ExecContext(ctx, `INSERT INTO loom_devops.bus_inbox
    (site_id,id,sender,recipient,kind,request_id,payload)
    SELECT site_id,id,sender,recipient,kind,request_id,payload
    FROM loom_devops.bus_outbox WHERE site_id=$1 AND id=$2 AND raw=$3
    ON CONFLICT(site_id,id) DO NOTHING`, r.site, e.MessageID, d.Raw)
	if err != nil {
		return err
	}
	n, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if n == 1 {
		if _, err = tx.ExecContext(ctx, "SELECT pg_notify($1,'bus')", r.channel()); err != nil {
			return err
		}
	}
	return tx.Commit()
}
