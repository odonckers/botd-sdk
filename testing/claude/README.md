# A stand-in Claude Code for tests

Run `./testing/claude/claude --version` from the root with Python 3. The fixture prints a simulated Claude Code version.

`claude` replays Claude Code's stream-json output from recorded scripts, so each package's tests run real turns through a real botd without a model or an account. Put this folder first on the disposable daemon’s `PATH` only. The fixture simulates authentication.

The `.script` files are copied from botd's `crates/botd-harness-claude/tests/fixtures/` at the commit in [SOURCE](../../protocol/SOURCE). A message that starts with `approval:` plays `approval.script`, which waits for an approval. Any other message plays `turn.script`: streamed text, a failed command, a file edit, a tool call and usage.
