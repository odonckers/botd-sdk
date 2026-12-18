import type { ShellChange, ShellSnapshot } from "./types.ts";

type Change<K extends ShellChange["kind"]> = Extract<ShellChange, { kind: K }>;

/**
 * How each shell change folds into the shell, one row per kind, as botd's
 * own reducer does it. A row is kept in id order.
 */
const FOLDS: { [K in ShellChange["kind"]]: (shell: ShellSnapshot, change: Change<K>) => ShellSnapshot } = {
  project_upserted: (s, c) => ({ ...s, projects: upsert(s.projects, c.project, (p) => p.id) }),
  project_removed: (s, c) => ({ ...s, projects: s.projects.filter((p) => p.id !== c.project) }),
  thread_upserted: (s, c) => ({ ...s, threads: upsert(s.threads, c.thread, (t) => t.id) }),
  bot_upserted: (s, c) => ({ ...s, bots: upsert(s.bots ?? [], c.bot, (b) => b.id) }),
  bot_removed: (s, c) => ({ ...s, bots: (s.bots ?? []).filter((b) => b.id !== c.bot) }),
  task_upserted: (s, c) => ({ ...s, tasks: upsert(s.tasks ?? [], c.task, (t) => t.id) }),
  task_removed: (s, c) => ({ ...s, tasks: (s.tasks ?? []).filter((t) => t.id !== c.task) }),
  decision_opened: (s, c) => ({
    ...s,
    decisions: [...s.decisions.filter((d) => d.request !== c.decision.request), c.decision],
  }),
  decision_closed: (s, c) => ({ ...s, decisions: s.decisions.filter((d) => d.request !== c.request) }),
  agent_decision_opened: (s, c) => ({
    ...s,
    agent_decisions: [...(s.agent_decisions ?? []).filter((d) => d.decision !== c.decision.decision), c.decision],
  }),
  agent_decision_closed: (s, c) => ({
    ...s,
    agent_decisions: (s.agent_decisions ?? []).filter((d) => d.decision !== c.decision),
  }),
};

/** Folds shell changes into a shell. A change of a kind this package does not know changes nothing. */
export function applyShellChanges(shell: ShellSnapshot, changes: ShellChange[]): ShellSnapshot {
  return changes.reduce((s, change) => {
    const fold = FOLDS[change.kind] as ((s: ShellSnapshot, c: ShellChange) => ShellSnapshot) | undefined;
    return fold ? fold(s, change) : s;
  }, shell);
}

/** Replaces the row with `row`'s key, or inserts it in key order. */
function upsert<T>(rows: T[], row: T, key: (row: T) => string): T[] {
  const k = key(row);
  const at = rows.findIndex((r) => key(r) >= k);
  if (at === -1) return [...rows, row];
  if (key(rows[at]!) === k) return rows.with(at, row);
  return [...rows.slice(0, at), row, ...rows.slice(at)];
}
