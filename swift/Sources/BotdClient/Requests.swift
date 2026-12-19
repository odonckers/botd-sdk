import Foundation

/// The requests a phone sends most, typed. Everything else goes through
/// `request(_:)` and `command(id:retryFor:_:)`.
extension Client {
    /// A message sent to a thread: the turn it queued, and the log
    /// sequence a view must reach to show it.
    public struct Sent: Sendable, Hashable {
        public var turn: Wire.TurnId
        public var item: Wire.ItemId
        public var through: Wire.Sequence?
    }

    /// What the server is and offers: its profiles, defaults and default bot.
    public func describeServer() async throws -> Wire.ServerInfo {
        guard case .server(let info) = try await request(.describeServer(.init())) else {
            throw BotdError(.unexpected, "botd did not describe itself.")
        }
        return info
    }

    /// Sends a message to a thread, such as a bot's standing thread, which
    /// queues a turn. Throws `rejected` when botd rejects it.
    public func sendMessage(_ text: String, to thread: Wire.ThreadId) async throws -> Sent {
        let turn = Wire.TurnId.v7()
        let item = Wire.ItemId.v7()
        let message = Wire.ThreadCommand.sendMessage(.init(item: item, message: .init(text: text), turn: turn))
        let through = try accepted(await command { id in
            .threadCommand(.init(command: message, commandID: id, thread: thread))
        })
        return Sent(turn: turn, item: item, through: through)
    }

    /// Answers a decision an agent raised, from the shell's
    /// `agentDecisions`, on the thread that raised it. Throws `rejected`
    /// when botd rejects the answer.
    @discardableResult
    public func answerDecision(_ decision: Wire.DecisionId, in thread: Wire.ThreadId, with answer: Wire.DecisionAnswer)
        async throws -> Wire.Sequence?
    {
        let command = Wire.ThreadCommand.answerDecision(.init(answer: answer, decision: decision))
        return try accepted(await self.command { id in
            .threadCommand(.init(command: command, commandID: id, thread: thread))
        })
    }

    /// The devices paired with the server.
    public func listDevices() async throws -> [Wire.DeviceInfo] {
        guard case .devices(let answer) = try await request(.listDevices) else {
            throw BotdError(.unexpected, "botd did not list its devices.")
        }
        return answer.devices
    }

    /// The `through` of an accepted command, or the rejection as an error.
    private func accepted(_ answer: Wire.ResponseBody) throws -> Wire.Sequence? {
        guard case .outcome(let outcome) = answer else {
            throw BotdError(.unexpected, "botd answered a command with \(answer.kind).")
        }
        switch outcome {
        case .accepted(let accepted):
            return accepted.through
        case .rejected(let rejected):
            throw BotdError(.rejected, "botd rejected the command: \(rejected.rejection.type).",
                            rejection: rejected.rejection)
        case .other:
            throw BotdError(.unexpected, "botd answered a command with an outcome this package does not know.")
        }
    }
}
