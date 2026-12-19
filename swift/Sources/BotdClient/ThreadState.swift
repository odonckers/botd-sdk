/// Text streaming on one channel of an item that is not recorded or closed yet.
public struct Streaming: Sendable, Hashable {
    public var turn: Wire.TurnId
    public var item: Wire.ItemId
    public var channel: Wire.DeltaChannel
    public var text: String
}

/// A thread as a front end shows it: the server's transcript window,
/// folded forward by each event, and the text still streaming.
public struct ThreadState: Sendable, Hashable {
    /// The thread's stream. `stream.thread` is nil until the thread is
    /// created. It holds the latest turns: the first turn's `ordinal` says
    /// how many earlier ones the server left out.
    public var stream: Wire.ThreadStream
    /// Text streaming for items, in the order it began. Best effort, and
    /// dropped once the item is recorded or closed or its turn settles.
    public var streaming: [Streaming]
    /// Command and tool items whose output this state lacks. Fetch one with
    /// an `item_output` request.
    public var elided: [Wire.ItemId]

    /// A state from a snapshot, which carries no output bodies.
    public init(snapshot stream: Wire.ThreadStream) {
        self.stream = stream
        streaming = []
        elided = (stream.thread?.items ?? []).filter { $0.outcome?.result != nil }.map(\.id)
    }

    /// Folds one recorded event in. Returns nil when the event does not
    /// follow the state, or is an inbox or decision event, which this
    /// package leaves to a fresh snapshot: the caller then subscribes again.
    public func applying(_ record: Wire.ThreadRecord) -> ThreadState? {
        guard record.version == stream.version + 1 else { return nil }
        var next = self
        next.stream.version = record.version
        // An event this build of botd could not read still takes its version.
        guard let event = record.event else { return next }
        if case .threadCreated(let spec) = event {
            if stream.thread != nil { return next }
            next.stream.thread = Wire.Thread(
                archived: false, createdAt: record.recordedAt, id: stream.id, items: [],
                lastActivityAt: record.recordedAt, model: spec.model, permissionMode: spec.permissionMode,
                profile: spec.profile, project: spec.project, requests: [], title: spec.title, turns: [],
                askBefore: spec.askBefore, openedBy: spec.openedBy, origin: spec.origin, role: spec.role,
                tools: spec.tools)
            return next
        }
        guard var thread = stream.thread else { return next }
        thread.lastActivityAt = record.recordedAt
        guard let folded = fold(thread, event) else { return nil }
        next.stream.thread = folded
        switch event {
        case .itemRecorded(let e):
            if record.outputElided == true { next.elided.append(e.item) }
            next.streaming.removeAll { $0.item == e.item }
        case .itemClosed(let e):
            if record.outputElided == true { next.elided.append(e.item) }
            next.streaming.removeAll { $0.item == e.item }
        case .turnSettled(let e):
            next.streaming.removeAll { $0.turn == e.turn }
        default:
            break
        }
        return next
    }

    /// Adds streamed text to the item it belongs to, unless that item is
    /// already recorded with its outcome.
    public func applying(_ delta: Wire.Delta) -> ThreadState {
        guard delta.thread == stream.id else { return self }
        if stream.thread?.items.contains(where: { $0.id == delta.item && $0.outcome != nil }) == true { return self }
        var next = self
        if let at = next.streaming.firstIndex(where: { $0.item == delta.item && $0.channel == delta.channel }) {
            next.streaming[at].text += delta.text
        } else {
            next.streaming.append(Streaming(turn: delta.turn, item: delta.item, channel: delta.channel, text: delta.text))
        }
        return next
    }
}

/// Folds an event into a created thread, or nil for one this package
/// leaves to a fresh snapshot.
private func fold(_ thread: Wire.Thread, _ event: Wire.ThreadEvent) -> Wire.Thread? {
    var t = thread
    func turn(_ id: Wire.TurnId, _ change: (inout Wire.Turn) -> Void) {
        if let at = t.turns.firstIndex(where: { $0.id == id }) { change(&t.turns[at]) }
    }
    func item(_ id: Wire.ItemId, _ change: (inout Wire.Item) -> Void) {
        if let at = t.items.firstIndex(where: { $0.id == id }) { change(&t.items[at]) }
    }
    switch event {
    case .threadCreated:
        break
    case .threadRenamed(let e):
        t.title = e.title
    case .threadArchived:
        t.archived = true
    case .threadUnarchived:
        t.archived = false
    case .permissionModeSet(let e):
        t.permissionMode = e.mode
    case .modelSet(let e):
        t.model = e.model
    case .nativeThreadBound(let e):
        t.native = Wire.NativeBinding(native: e.native, profile: e.profile)
    case .turnQueued(let e):
        // A turn that carries an inbox item also changes the inbox.
        if e.carries != nil { return nil }
        t.turns.append(Wire.Turn(
            id: e.turn, interruptRequested: false, ordinal: (t.turns.last?.ordinal ?? 0) + 1, prompt: e.item,
            promptDropped: false, ran: false, state: .queued, hops: e.hops))
        t.items.append(Wire.Item(
            content: Wire.ItemContent(userMessage: e.message), id: e.item, turn: e.turn,
            outcome: Wire.ItemOutcome(status: .completed)))
    case .turnCancelled(let e):
        let prompt = t.turns.first { $0.id == e.turn }?.prompt
        turn(e.turn) { $0.state = .cancelled }
        if let prompt { item(prompt) { $0.outcome = Wire.ItemOutcome(status: .interrupted) } }
    case .turnStarting(let e):
        turn(e.turn) {
            $0.state = .starting
            $0.settings = Wire.TurnSettings(model: e.model, permissionMode: e.permissionMode, profile: e.profile)
        }
    case .turnPrimed(let e):
        turn(e.turn) { $0.priming = e.priming }
    case .turnRunning(let e):
        turn(e.turn) {
            $0.state = .running
            $0.ran = true
        }
    case .promptDropped(let e):
        turn(e.turn) { $0.promptDropped = true }
    case .interruptRequested(let e):
        turn(e.turn) { $0.interruptRequested = true }
    case .itemRecorded(let e):
        t.items.append(Wire.Item(content: Wire.ItemContent(harness: e.content), id: e.item, turn: e.turn,
                                 outcome: e.outcome))
    case .itemClosed(let e):
        item(e.item) { $0.outcome = e.outcome }
    case .requestOpened(let e):
        t.requests.append(Wire.Request(details: e.details, id: e.request, turn: e.turn))
    case .requestResolved(let e):
        if let at = t.requests.firstIndex(where: { $0.id == e.request }) { t.requests[at].resolution = e.resolution }
    case .usageRecorded(let e):
        turn(e.turn) { $0.usage = e.usage }
    case .turnFinishing(let e):
        turn(e.turn) { $0.state = .finishing(.init(outcome: e.outcome)) }
    case .turnSettled(let e):
        turn(e.turn) {
            if case .finishing(let finishing) = $0.state {
                $0.state = .settled(.init(checkpoint: e.checkpoint, outcome: finishing.outcome))
            }
        }
    case .inboxQueued, .inboxDropped, .decisionRaised, .decisionAnswered, .decisionWithdrawn:
        return nil
    case .other:
        // A kind added after this package takes its version and changes
        // nothing, as the protocol says.
        break
    }
    return t
}
