package botd

import (
	"encoding/json"
	"slices"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// ApplyShellChanges folds shell changes into a shell, as botd's own
// reducer does: a row is kept in id order. A change of a kind this package
// does not know changes nothing. It returns false when a change does not
// parse, so the caller takes a fresh snapshot.
func ApplyShellChanges(shell protocol.ShellSnapshot, changes []protocol.ShellChange) (protocol.ShellSnapshot, bool) {
	for _, c := range changes {
		fold, known := shellFolds[c.Kind]
		if !known {
			continue
		}
		var ok bool
		if shell, ok = fold(shell, c); !ok {
			return shell, false
		}
	}
	return shell, true
}

type shellFold func(protocol.ShellSnapshot, protocol.ShellChange) (protocol.ShellSnapshot, bool)

// shellFolds says how each kind of shell change folds into the shell.
var shellFolds = map[string]shellFold{
	"project_upserted": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var p protocol.ProjectSummary
		ok := decode(c.Project, &p)
		s.Projects = upsert(s.Projects, p, func(p protocol.ProjectSummary) protocol.ProjectId { return p.ID })
		return s, ok
	},
	"project_removed": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var id protocol.ProjectId
		ok := decode(c.Project, &id)
		s.Projects = without(s.Projects, func(p protocol.ProjectSummary) bool { return p.ID == id })
		return s, ok
	},
	"thread_upserted": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		if c.Thread == nil {
			return s, false
		}
		s.Threads = upsert(s.Threads, *c.Thread, func(t protocol.ThreadSummary) protocol.ThreadId { return t.ID })
		return s, true
	},
	"bot_upserted": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var b protocol.BotSummary
		ok := decode(c.Bot, &b)
		s.Bots = upsert(s.Bots, b, func(b protocol.BotSummary) protocol.BotId { return b.ID })
		return s, ok
	},
	"bot_removed": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var id protocol.BotId
		ok := decode(c.Bot, &id)
		s.Bots = without(s.Bots, func(b protocol.BotSummary) bool { return b.ID == id })
		return s, ok
	},
	"task_upserted": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var t protocol.TaskSummary
		ok := decode(c.Task, &t)
		s.Tasks = upsert(s.Tasks, t, func(t protocol.TaskSummary) protocol.TaskId { return t.ID })
		return s, ok
	},
	"task_removed": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var id protocol.TaskId
		ok := decode(c.Task, &id)
		s.Tasks = without(s.Tasks, func(t protocol.TaskSummary) bool { return t.ID == id })
		return s, ok
	},
	"decision_opened": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var d protocol.Decision
		ok := decode(c.Decision, &d)
		s.Decisions = append(without(s.Decisions, func(x protocol.Decision) bool { return x.Request == d.Request }), d)
		return s, ok
	},
	"decision_closed": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		s.Decisions = without(s.Decisions, func(x protocol.Decision) bool { return x.Request == c.Request })
		return s, true
	},
	"agent_decision_opened": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var d protocol.AgentDecision
		ok := decode(c.Decision, &d)
		s.AgentDecisions = append(without(s.AgentDecisions, func(x protocol.AgentDecision) bool { return x.Decision == d.Decision }), d)
		return s, ok
	},
	"agent_decision_closed": func(s protocol.ShellSnapshot, c protocol.ShellChange) (protocol.ShellSnapshot, bool) {
		var id protocol.DecisionId
		ok := decode(c.Decision, &id)
		s.AgentDecisions = without(s.AgentDecisions, func(x protocol.AgentDecision) bool { return x.Decision == id })
		return s, ok
	},
}

func decode(raw json.RawMessage, into any) bool {
	return len(raw) > 0 && json.Unmarshal(raw, into) == nil
}

// upsert replaces the row with row's key, or inserts it in key order. It
// never changes rows in place, so earlier values stay as they were.
func upsert[T any, K ~string](rows []T, row T, key func(T) K) []T {
	k := key(row)
	at := slices.IndexFunc(rows, func(r T) bool { return key(r) >= k })
	out := slices.Clone(rows)
	switch {
	case at == -1:
		return append(out, row)
	case key(rows[at]) == k:
		out[at] = row
		return out
	default:
		return slices.Insert(out, at, row)
	}
}

func without[T any](rows []T, drop func(T) bool) []T {
	return slices.DeleteFunc(slices.Clone(rows), drop)
}
