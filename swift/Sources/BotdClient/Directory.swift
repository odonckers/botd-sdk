import Foundation

/// A successful empty answer differs from an older daemon without the method.
public enum ContactDirectory: Sendable, Equatable {
    case unsupported
    case available([DirectoryContact])
}

/// An authorized entry from one live connection. Persist only the optional key and address.
public struct DirectoryContact: Sendable, Equatable {
    /// Only bundled artwork can be selected by a daemon.
    public enum Avatar: String, Sendable { case orbit, blink, bounce }

    public let key: ContactKey?
    public let bot: Wire.BotId
    public let address: String
    public let standingThread: Wire.ThreadId?
    public let role: Wire.Role
    public let avatar: Avatar?
    fileprivate let session: UUID
}

private struct DirectoryAnswer: Decodable {
    struct Entry: Decodable {
        let id: Wire.BotId
        let name: String
        let standing_thread: Wire.ThreadId?
        let avatar: String?
    }
    let kind: String
    let entries: [Entry]
}

extension Client {
    /// Read the public list or resolve one exact address without consulting the shell.
    public func contactDirectory(address: String? = nil) async throws -> ContactDirectory {
        guard let session = directorySession else { throw BotdError(.notConnected, "No active daemon.") }
        let hello = session.hello
        guard hello.role == .operator || hello.role == .observer else {
            throw BotdError(.forbidden, "This role cannot read contacts.")
        }
        let label = #"\A[a-z0-9-]{1,64}\z"#
        let uuid = #"\A[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\z"#
        let invalid = BotdError(.malformed, "Invalid contact directory response.")
        guard hello.server.range(of: label, options: .regularExpression) != nil else { throw invalid }
        var body: [String: JSONValue] = ["method": .string("list_contacts")]
        if let address {
            let parts = address.components(separatedBy: "@")
            guard parts.count == 2, parts.allSatisfy({ $0.range(of: label, options: .regularExpression) != nil }) else {
                throw BotdError(.malformed, "Expected an exact bot@server address.")
            }
            guard parts[1] == hello.server else { return .available([]) }
            body = ["method": .string("resolve_contact"), "address": .string(address)]
        }
        let response: Wire.ResponseBody
        do {
            response = try await request(.other(.object(body)))
        } catch let error as BotdError where error.code.rawValue == "unknown_method" {
            guard directorySession?.id == session.id else { throw BotdError(.unavailable, "Connection changed.") }
            return .unsupported
        }
        guard directorySession?.id == session.id else { throw BotdError(.unavailable, "Connection changed.") }
        guard case .other(let raw) = response,
            let answer = try? JSONDecoder().decode(DirectoryAnswer.self, from: JSONEncoder().encode(raw)),
            answer.kind == "contacts", address == nil || answer.entries.count <= 1
        else { throw invalid }
        var ids = Set<Wire.BotId>()
        var names = Set<String>()
        return .available(try answer.entries.map { entry in
            let display = entry.name + "@" + hello.server
            guard entry.id.rawValue.range(of: uuid, options: .regularExpression) != nil,
                entry.name.range(of: label, options: .regularExpression) != nil,
                entry.name != "person", entry.name != "botd", address == nil || address == display,
                ids.insert(entry.id).inserted, names.insert(entry.name).inserted
            else { throw invalid }
            if let thread = entry.standing_thread, thread.rawValue.range(of: uuid, options: .regularExpression) == nil {
                throw invalid
            }
            return DirectoryContact(
                key: session.pin.map { ContactKey(fingerprint: $0, bot: entry.id) },
                bot: entry.id, address: display, standingThread: entry.standing_thread, role: hello.role,
                avatar: entry.avatar.flatMap(DirectoryContact.Avatar.init(rawValue:)), session: session.id)
        })
    }

    /// Resolve again on the selected connection immediately before an operator send.
    public func contactThread(_ contact: DirectoryContact) async throws -> Wire.ThreadId {
        guard contact.role == .operator else { throw BotdError(.forbidden, "An observer cannot send.") }
        return try await currentContactThread(contact)
    }

    /// Recheck the selection and subscribe on this client. Wait for the view to become live.
    public func subscribeContact(_ contact: DirectoryContact) async throws -> LiveView<ThreadState> {
        let id = try await currentContactThread(contact)
        guard directorySession?.id == contact.session else { throw BotdError(.unavailable, "Connection changed.") }
        return thread(id)
    }

    private func currentContactThread(_ contact: DirectoryContact) async throws -> Wire.ThreadId {
        guard directorySession?.id == contact.session, let target = contact.standingThread,
            case .available(let rows) = try await contactDirectory(address: contact.address),
            let row = rows.first, row.session == contact.session, row.bot == contact.bot, row.key == contact.key,
            row.role == contact.role, row.standingThread == target, directorySession?.id == contact.session
        else { throw BotdError(.unavailable, "Refresh the contact before continuing.") }
        return target
    }
}
