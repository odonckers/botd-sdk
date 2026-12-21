import Foundation

/// Portable reference. Use only a certificate pin verified on this connection.
public struct ContactKey: Codable, Hashable, Sendable {
    public let fingerprint: String
    public let bot: Wire.BotId
}

/// One shell reading. Inventory only. The hello role grants no per-bot permission.
public struct Contact: Hashable, Sendable {
    public fileprivate(set) var key: ContactKey?
    public let bot: Wire.BotId
    public let address: String
    public let sync: Sync
    public let standingThread: Wire.ThreadId?
    public let role: Wire.Role
    public let directoryPolicy = "unknown"
}

private func contactID(_ value: String) -> Bool {
    value.range(of: #"\A[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\z"#, options: .regularExpression) != nil
}

/// Supply the TLS fingerprint verified by the paired connection on every route.
public func listContacts(
    fingerprint: String, server: String, shell: Wire.ShellSnapshot?, sync: Sync, role: Wire.Role
) -> [Contact] {
    guard fingerprint.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil else { return [] }
    var rows = sessionContacts(server: server, shell: shell, sync: sync, role: role)
    for i in rows.indices {
        rows[i].key = ContactKey(fingerprint: fingerprint, bot: rows[i].bot)
    }
    return rows
}

/// Transient inventory for a single authorized session. No durable key.
public func sessionContacts(
    server: String, shell: Wire.ShellSnapshot?, sync: Sync, role: Wire.Role
) -> [Contact] {
    let name = #"\A[a-z0-9-]{1,64}\z"#
    guard let shell, sync == .live, role == .operator || role == .observer,
        server.range(of: name, options: .regularExpression) != nil
    else { return [] }
    var ids = Set<Wire.BotId>()
    var names = Set<String>()
    var rows: [Contact] = []
    var owners: [Wire.ThreadId: Wire.BotId] = [:]
    for thread in shell.threads where !thread.archived && thread.parent == nil && thread.task == nil {
        owners[thread.id] = thread.bot
    }
    for bot in shell.bots ?? [] {
        guard ids.insert(bot.id).inserted, names.insert(bot.name).inserted,
            contactID(bot.id.rawValue), bot.name != "person", bot.name != "botd",
            bot.name.range(of: name, options: .regularExpression) != nil
        else { return [] }
        let thread = bot.standingThread.flatMap {
            owners[$0] == bot.id && contactID($0.rawValue) ? $0 : nil
        }
        rows.append(Contact(
            key: nil, bot: bot.id,
            address: "\(bot.name)@\(server)", sync: sync,
            standingThread: thread, role: role))
    }
    return rows
}

/// Look up a saved reference in the current live inventory.
public func resolveContact(_ saved: ContactKey, in rows: [Contact]) -> Contact? {
    rows.first { $0.sync == .live && $0.key == saved }
}
