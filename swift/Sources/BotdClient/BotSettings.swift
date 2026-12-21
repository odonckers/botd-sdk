import Foundation

/// A saved projection for one operator connection. Read again after each save attempt.
public struct BotSettings: Sendable {
    public struct Avatar: Sendable {
        /// An unfamiliar saved identifier is preserved until explicitly changed.
        public let value: String?
        public let choices: [DirectoryContact.Avatar]
    }

    public let bot: Wire.BotId
    /// Nil inherits the description. An empty string is explicit.
    public let description: String?
    /// Nil means the server did not offer this control.
    public let avatar: Avatar?
    /// True only when this form offers both controls and a single combined commit.
    public let atomicDescriptionAvatar: Bool
    fileprivate let revision: String
    fileprivate let session: UUID
}

public enum BotSettingEdit: Sendable {
    case setDescription(String)
    case clearDescription
    case setAvatar(DirectoryContact.Avatar)
    case clearAvatar
}

private let invalidForm = BotdError(.malformed, "Invalid bot settings response.")

private func optionalText(_ value: JSONValue?) throws -> String? {
    switch value {
    case .null: return nil
    case .string(let text): return text
    default: throw invalidForm
    }
}

extension Client {
    private func settingsRequest(_ body: [String: JSONValue], session: UUID) async throws -> JSONValue {
        guard let live = directorySession else { throw BotdError(.notConnected, "No active daemon.") }
        guard live.hello.role == .operator else { throw BotdError(.forbidden, "Operator required.") }
        guard live.id == session else { throw BotdError("config_conflict", "Read the settings again.") }
        let response: Wire.ResponseBody
        do {
            response = try await request(.other(.object(body)))
        } catch {
            let code = (error as? BotdError)?.code.rawValue ?? ""
            let known = ["unknown_method", "config_conflict", "invalid_config", "forbidden",
                         "unavailable", "unauthenticated", "malformed", "not_found", "too_large"]
            throw BotdError(known.contains(code) ? .init(code) : .unavailable, "Could not confirm bot settings.")
        }
        guard directorySession?.id == session else { throw BotdError(.unavailable, "Connection changed.") }
        guard case .other(let raw) = response else { throw invalidForm }
        return raw
    }

    /// Use a managed bot UUID. An older daemon throws unknown_method.
    public func readBotSettings(bot: Wire.BotId) async throws -> BotSettings {
        guard let session = directorySession?.id else { throw BotdError(.notConnected, "No active daemon.") }
        let raw = try await settingsRequest(["method": .string("read_bot_settings"), "bot": .string(bot.rawValue)],
                                            session: session)
        guard raw["kind"] == .string("bot_settings"), let form = raw["settings"],
            form["bot"] == .string(bot.rawValue), case .string(let revision) = form["revision"], !revision.isEmpty
        else { throw invalidForm }
        var avatar: BotSettings.Avatar?
        if let control = form["avatar"], control != .null {
            guard case .array(let choices) = control["choices"] else { throw invalidForm }
            let offered = try choices.compactMap { choice -> DirectoryContact.Avatar? in
                guard case .string(let name) = choice else { throw invalidForm }
                return DirectoryContact.Avatar(rawValue: name)
            }
            avatar = .init(value: try optionalText(control["value"]), choices: offered)
        }
        return BotSettings(bot: bot, description: try optionalText(form["description"]), avatar: avatar,
                           atomicDescriptionAvatar: avatar != nil && form["atomic_description_avatar"] == .bool(true),
                           revision: revision, session: session)
    }

    /// Confirms persistence only. Never retry a stale or unconfirmed save automatically.
    public func saveBotSettings(_ form: BotSettings, edit: BotSettingEdit) async throws {
        try await saveBotSettings(form, edits: [edit])
    }

    /// One save request, with at most one operation per field. Never split a draft.
    public func saveBotSettings(_ form: BotSettings, edits: [BotSettingEdit]) async throws {
        guard edits.count == 1 || (edits.count == 2 && form.atomicDescriptionAvatar) else {
            throw BotdError("invalid_config", "Unsupported bot settings combination.")
        }
        var fields = Set<String>()
        let operations = try edits.map { edit -> JSONValue in
            let (field, operation) = try settingsOperation(edit, form: form)
            guard fields.insert(field).inserted else { throw BotdError("invalid_config", "Duplicate field.") }
            return .object(operation)
        }
        let raw = try await settingsRequest([
            "method": .string("save_bot_settings"), "bot": .string(form.bot.rawValue),
            "expected_revision": .string(form.revision), "edits": .array(operations),
        ], session: form.session)
        guard raw["kind"] == .string("bot_settings_saved") else { throw invalidForm }
    }

    private func settingsOperation(_ edit: BotSettingEdit, form: BotSettings) throws -> (String, [String: JSONValue]) {
        let unsupported = BotdError("invalid_config", "This animation is unavailable.")
        switch edit {
        case .setDescription(let text):
            return ("description", ["op": .string("set_description"), "value": .string(text)])
        case .clearDescription:
            return ("description", ["op": .string("clear_description")])
        case .setAvatar(let choice):
            guard form.avatar?.choices.contains(choice) == true else { throw unsupported }
            return ("avatar", ["op": .string("set_avatar"), "value": .string(choice.rawValue)])
        case .clearAvatar:
            guard form.avatar != nil else { throw unsupported }
            return ("avatar", ["op": .string("clear_avatar")])
        }
    }
}
