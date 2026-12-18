package botd

import (
	"slices"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// Streaming is text streaming on one channel of an item that is not
// recorded or closed yet.
type Streaming struct {
	Turn    protocol.TurnId
	Item    protocol.ItemId
	Channel protocol.DeltaChannel
	Text    string
}

// ThreadState is a thread as a front end shows it: the server's transcript
// window, folded forward by each event, and the text still streaming.
// Values are never changed in place: each fold returns a new one.
type ThreadState struct {
	// Stream.Thread is nil until the thread is created. It holds the
	// latest turns: the first turn's Ordinal says how many earlier ones
	// the server left out.
	Stream protocol.ThreadStream
	// Text streaming for items, in the order it began. Best effort, and
	// dropped once the item is recorded or closed or its turn settles.
	Streaming []Streaming
	// Command and tool items whose output this state lacks. Fetch one with
	// an item_output request.
	Elided []protocol.ItemId
}

// ThreadFromSnapshot starts a thread state from a snapshot's stream.
func ThreadFromSnapshot(stream protocol.ThreadStream) ThreadState {
	// A snapshot carries no output bodies.
	var elided []protocol.ItemId
	if stream.Thread != nil {
		for _, i := range stream.Thread.Items {
			if i.Outcome != nil && i.Outcome.Result != nil {
				elided = append(elided, i.ID)
			}
		}
	}
	return ThreadState{Stream: stream, Elided: elided}
}

// ApplyThreadRecord folds one recorded event in. It returns false when the
// event does not follow the state, or is an inbox or decision event, which
// this package leaves to a fresh snapshot: the caller then subscribes
// again.
func ApplyThreadRecord(state ThreadState, record protocol.ThreadRecord) (ThreadState, bool) {
	stream := state.Stream
	if record.Version != stream.Version+1 {
		return state, false
	}
	next := state
	next.Stream.Version = record.Version
	event := record.Event
	// An event this build of botd could not read still takes its version.
	if event == nil {
		return next, true
	}
	if event.Type == "thread_created" {
		if stream.Thread != nil {
			return next, true
		}
		var model protocol.ModelSelection
		if event.Model != nil {
			model = *event.Model
		}
		next.Stream.Thread = &protocol.Thread{
			ID:             stream.ID,
			Model:          model,
			Origin:         event.Origin,
			PermissionMode: event.PermissionMode,
			Profile:        event.Profile,
			Project:        event.Project,
			Role:           event.Role,
			Title:          event.Title,
			Tools:          event.Tools,
			CreatedAt:      record.RecordedAt,
			LastActivityAt: record.RecordedAt,
			Turns:          []protocol.Turn{},
			Items:          []protocol.Item{},
			Requests:       []protocol.Request{},
		}
		return next, true
	}
	if stream.Thread == nil {
		return next, true
	}
	thread := *stream.Thread
	thread.LastActivityAt = record.RecordedAt
	if !foldThread(&thread, event) {
		return state, false
	}
	next.Stream.Thread = &thread
	recordsItem := event.Type == "item_recorded" || event.Type == "item_closed"
	if recordsItem {
		var item protocol.ItemId
		if !decode(event.Item, &item) {
			return state, false
		}
		if record.OutputElided != nil && *record.OutputElided {
			next.Elided = append(slices.Clip(next.Elided), item)
		}
		next.Streaming = without(next.Streaming, func(s Streaming) bool { return s.Item == item })
	}
	if event.Type == "turn_settled" {
		next.Streaming = without(next.Streaming, func(s Streaming) bool { return s.Turn == event.Turn })
	}
	return next, true
}

// foldThread folds an event into a copy of a created thread, and returns
// false for one this package leaves to a fresh snapshot.
func foldThread(t *protocol.Thread, e *protocol.ThreadEvent) bool {
	turn := func(id protocol.TurnId, change func(*protocol.Turn)) {
		t.Turns = slices.Clone(t.Turns)
		for i := range t.Turns {
			if t.Turns[i].ID == id {
				change(&t.Turns[i])
			}
		}
	}
	item := func(id protocol.ItemId, change func(*protocol.Item)) {
		t.Items = slices.Clone(t.Items)
		for i := range t.Items {
			if t.Items[i].ID == id {
				change(&t.Items[i])
			}
		}
	}
	switch e.Type {
	case "thread_renamed":
		t.Title = e.Title
	case "thread_archived":
		t.Archived = true
	case "thread_unarchived":
		t.Archived = false
	case "permission_mode_set":
		t.PermissionMode = e.Mode
	case "model_set":
		if e.Model == nil {
			return false
		}
		t.Model = *e.Model
	case "native_thread_bound":
		t.Native = &protocol.NativeBinding{Profile: e.Profile, Native: e.Native}
	case "turn_queued":
		// A turn that carries an inbox item also changes the inbox.
		var prompt protocol.ItemId
		if e.Carries != "" || e.Message == nil || !decode(e.Item, &prompt) {
			return false
		}
		var ordinal int64 = 1
		if n := len(t.Turns); n > 0 {
			ordinal = t.Turns[n-1].Ordinal + 1
		}
		t.Turns = append(slices.Clip(t.Turns), protocol.Turn{
			ID:      e.Turn,
			Ordinal: ordinal,
			Prompt:  prompt,
			State:   protocol.TurnState{Phase: "queued"},
			Hops:    e.Hops,
		})
		t.Items = append(slices.Clip(t.Items), protocol.Item{
			ID:      prompt,
			Turn:    e.Turn,
			Content: protocol.ItemContent{UserMessage: e.Message},
			Outcome: &protocol.ItemOutcome{Status: "completed"},
		})
	case "turn_cancelled":
		var prompt protocol.ItemId
		turn(e.Turn, func(x *protocol.Turn) {
			x.State = protocol.TurnState{Phase: "cancelled"}
			prompt = x.Prompt
		})
		if prompt != "" {
			item(prompt, func(p *protocol.Item) { p.Outcome = &protocol.ItemOutcome{Status: "interrupted"} })
		}
	case "turn_starting":
		var model protocol.ModelSelection
		if e.Model != nil {
			model = *e.Model
		}
		turn(e.Turn, func(x *protocol.Turn) {
			x.State = protocol.TurnState{Phase: "starting"}
			x.Settings = &protocol.TurnSettings{Profile: e.Profile, Model: model, PermissionMode: e.PermissionMode}
		})
	case "turn_primed":
		turn(e.Turn, func(x *protocol.Turn) { x.Priming = e.Priming })
	case "turn_running":
		turn(e.Turn, func(x *protocol.Turn) {
			x.State = protocol.TurnState{Phase: "running"}
			x.Ran = true
		})
	case "prompt_dropped":
		turn(e.Turn, func(x *protocol.Turn) { x.PromptDropped = true })
	case "interrupt_requested":
		turn(e.Turn, func(x *protocol.Turn) { x.InterruptRequested = true })
	case "item_recorded":
		var id protocol.ItemId
		if !decode(e.Item, &id) {
			return false
		}
		recorded := protocol.Item{ID: id, Turn: e.Turn, Content: protocol.ItemContent{Harness: e.Content}}
		if len(e.Outcome) > 0 && string(e.Outcome) != "null" {
			recorded.Outcome = &protocol.ItemOutcome{}
			if !decode(e.Outcome, recorded.Outcome) {
				return false
			}
		}
		t.Items = append(slices.Clip(t.Items), recorded)
	case "item_closed":
		var id protocol.ItemId
		var outcome protocol.ItemOutcome
		if !decode(e.Item, &id) || !decode(e.Outcome, &outcome) {
			return false
		}
		item(id, func(x *protocol.Item) { x.Outcome = &outcome })
	case "request_opened":
		if e.Details == nil {
			return false
		}
		t.Requests = append(slices.Clip(t.Requests), protocol.Request{ID: e.Request, Turn: e.Turn, Details: *e.Details})
	case "request_resolved":
		t.Requests = slices.Clone(t.Requests)
		for i := range t.Requests {
			if t.Requests[i].ID == e.Request {
				t.Requests[i].Resolution = e.Resolution
			}
		}
	case "usage_recorded":
		turn(e.Turn, func(x *protocol.Turn) { x.Usage = e.Usage })
	case "turn_finishing":
		var outcome protocol.TurnOutcome
		if !decode(e.Outcome, &outcome) {
			return false
		}
		turn(e.Turn, func(x *protocol.Turn) { x.State = protocol.TurnState{Phase: "finishing", Outcome: &outcome} })
	case "turn_settled":
		turn(e.Turn, func(x *protocol.Turn) {
			if x.State.Phase == "finishing" {
				x.State = protocol.TurnState{Phase: "settled", Outcome: x.State.Outcome, Checkpoint: e.Checkpoint}
			}
		})
	case "inbox_queued", "inbox_dropped", "decision_raised", "decision_answered", "decision_withdrawn":
		return false
	default:
		// A kind added after this package takes its version and changes
		// nothing, as the protocol says.
	}
	return true
}

// ApplyDelta adds streamed text to the item it belongs to, unless that
// item is already recorded with its outcome.
func ApplyDelta(state ThreadState, delta protocol.Delta) ThreadState {
	if delta.Thread != state.Stream.ID {
		return state
	}
	if t := state.Stream.Thread; t != nil && slices.ContainsFunc(t.Items, func(i protocol.Item) bool {
		return i.ID == delta.Item && i.Outcome != nil
	}) {
		return state
	}
	at := slices.IndexFunc(state.Streaming, func(s Streaming) bool {
		return s.Item == delta.Item && s.Channel == delta.Channel
	})
	next := state
	next.Streaming = slices.Clone(state.Streaming)
	if at == -1 {
		next.Streaming = append(next.Streaming, Streaming{Turn: delta.Turn, Item: delta.Item, Channel: delta.Channel, Text: delta.Text})
	} else {
		next.Streaming[at].Text += delta.Text
	}
	return next
}
