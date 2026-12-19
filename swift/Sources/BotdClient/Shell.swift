/// Folds shell changes into a shell, as botd's own reducer does. A row is
/// kept in id order. A change of a kind this package does not know
/// changes nothing.
public func applyShellChanges(_ shell: Wire.ShellSnapshot, _ changes: [Wire.ShellChange]) -> Wire.ShellSnapshot {
    var s = shell
    for change in changes {
        switch change {
        case .projectUpserted(let c):
            s.projects = upsert(s.projects, c.project) { $0.id.rawValue }
        case .projectRemoved(let c):
            s.projects.removeAll { $0.id == c.project }
        case .threadUpserted(let c):
            s.threads = upsert(s.threads, c.thread) { $0.id.rawValue }
        case .botUpserted(let c):
            s.bots = upsert(s.bots ?? [], c.bot) { $0.id.rawValue }
        case .botRemoved(let c):
            s.bots = (s.bots ?? []).filter { $0.id != c.bot }
        case .taskUpserted(let c):
            s.tasks = upsert(s.tasks ?? [], c.task) { $0.id.rawValue }
        case .taskRemoved(let c):
            s.tasks = (s.tasks ?? []).filter { $0.id != c.task }
        case .decisionOpened(let c):
            s.decisions = s.decisions.filter { $0.request != c.decision.request } + [c.decision]
        case .decisionClosed(let c):
            s.decisions.removeAll { $0.request == c.request }
        case .agentDecisionOpened(let c):
            s.agentDecisions = (s.agentDecisions ?? []).filter { $0.decision != c.decision.decision } + [c.decision]
        case .agentDecisionClosed(let c):
            s.agentDecisions = (s.agentDecisions ?? []).filter { $0.decision != c.decision }
        case .other:
            break
        }
    }
    return s
}

/// Replaces the row with `row`'s key, or inserts it in key order.
private func upsert<T>(_ rows: [T], _ row: T, key: (T) -> String) -> [T] {
    var rows = rows
    let k = key(row)
    guard let at = rows.firstIndex(where: { key($0) >= k }) else {
        rows.append(row)
        return rows
    }
    if key(rows[at]) == k {
        rows[at] = row
    } else {
        rows.insert(row, at: at)
    }
    return rows
}
