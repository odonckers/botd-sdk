package botd

import (
	"context"
	"sync"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// Sync says how current a view is.
type Sync string

const (
	// Syncing: waiting for a snapshot or a resume. The value is the last
	// one known, if any.
	Syncing Sync = "syncing"
	// Live: following the server.
	Live Sync = "live"
	// Stale: the connection dropped. The value is what was last known.
	Stale Sync = "stale"
	// Failed: the server refused the subscription. Err says why.
	Failed Sync = "failed"
)

// Snapshot is a view's state at one moment.
type Snapshot[T any] struct {
	// Value is nil before a snapshot, after a route, server, role
	// or log change, or when the subscription fails.
	Value *T
	Sync  Sync
	// Why the server refused the subscription, when Sync is Failed.
	Err string
	// The last log sequence folded in, or nil before any and for a
	// snapshot of an empty log.
	Sequence *protocol.Sequence
	Closed   bool
}

// View is a live view of a subscription: the snapshot folded with every
// later event, in order. It stays readable while the connection is down
// and says so in Sync. It is safe for concurrent use.
type View[T any] struct {
	mu      sync.Mutex
	now     Snapshot[T]
	changed chan struct{}
	onClose func()
}

func newView[T any](onClose func()) *View[T] {
	return &View[T]{now: Snapshot[T]{Sync: Syncing}, changed: make(chan struct{}), onClose: onClose}
}

// Get returns the view as it stands now.
func (v *View[T]) Get() Snapshot[T] {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.now
}

// Changed returns a channel that closes on the view's next change. Read
// Get after it closes, then call Changed again: a slow reader skips to the
// latest state.
func (v *View[T]) Changed() <-chan struct{} {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.changed
}

// Until waits until ready holds for the view, checking now and on every
// change, and returns its value. It fails if the view closes or fails
// first, or ctx ends.
func (v *View[T]) Until(ctx context.Context, ready func(Snapshot[T]) bool) (T, error) {
	for {
		v.mu.Lock()
		now, changed := v.now, v.changed
		v.mu.Unlock()
		if now.Value != nil && ready(now) {
			return *now.Value, nil
		}
		var zero T
		if now.Closed {
			return zero, errorf("closed", "The view closed.")
		}
		if now.Sync == Failed {
			return zero, errorf("failed", "The subscription failed: %s", now.Err)
		}
		select {
		case <-changed:
		case <-ctx.Done():
			return zero, ctx.Err()
		}
	}
}

// Reached waits until the view is live and has folded sequence, such as an
// accepted command's Through. A nil sequence waits only for live.
func (v *View[T]) Reached(ctx context.Context, sequence *protocol.Sequence) (T, error) {
	return v.Until(ctx, func(s Snapshot[T]) bool {
		if s.Sync != Live {
			return false
		}
		if sequence == nil {
			return true
		}
		var at protocol.Sequence
		if s.Sequence != nil {
			at = *s.Sequence
		}
		return at >= *sequence
	})
}

// Close ends the subscription.
func (v *View[T]) Close() {
	v.mu.Lock()
	if v.now.Closed {
		v.mu.Unlock()
		return
	}
	v.now.Closed = true
	v.emit()
	v.mu.Unlock()
	v.onClose()
}

// set changes the view under its lock and wakes its readers.
func (v *View[T]) set(change func(*Snapshot[T])) {
	v.mu.Lock()
	defer v.mu.Unlock()
	change(&v.now)
	v.emit()
}

func (v *View[T]) emit() {
	close(v.changed)
	v.changed = make(chan struct{})
}
