"""Run directory or settings integration tests against a disposable botd from one selected revision."""

import argparse
import os
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = {
    "swift": (
        ".",
        [
            "swift",
            "test",
            "-j",
            "2",
            "--filter",
            "DirectoryTests.testDisposableDirectory",
        ],
    ),
    "typescript": (
        "typescript",
        ["node", "--test", "--experimental-strip-types", "test/directory.test.ts"],
    ),
    "python": (
        "python",
        ["uv", "run", "--frozen", "pytest", "-q", "tests/test_directory.py"],
    ),
    "go": (
        "go",
        ["go", "test", "-race", "-count=1", "-run", "Directory", "-v", "./botd"],
    ),
}


SETTINGS = {
    "swift": (".", ["swift", "test", "-j", "2", "--filter", "BotSettingsTests"]),
    "typescript": ("typescript", ["node", "--test", "--experimental-strip-types", "test/settings.test.ts"]),
    "python": ("python", ["uv", "run", "--frozen", "pytest", "-q", "tests/test_settings.py"]),
    "go": ("go", ["go", "test", "-race", "-count=1", "-run", "Settings", "-v", "./botd"]),
}


def run(binary, version, languages, settings=False):
    commands = SETTINGS if settings else COMMANDS
    bot_id = "00000000-0000-4000-8000-000000000007"
    with tempfile.TemporaryDirectory(prefix="botdir-", dir="/tmp") as directory:
        home = Path(directory)
        env = {
            "PATH": f"{ROOT / 'testing/claude'}:{os.environ['PATH']}",
            "HOME": directory,
        }
        for key, folder in [
            ("CONFIG_HOME", "config"),
            ("DATA_HOME", "data"),
            ("STATE_HOME", "state"),
            ("CACHE_HOME", "cache"),
            ("RUNTIME_DIR", "run"),
        ]:
            (home / folder).mkdir(mode=0o700)
            env["XDG_" + key] = str(home / folder)
        args = [str(binary.resolve())]
        if version != "old":
            args.append("serve")
            bots = home / "config/botd/bots"
            bots.mkdir(parents=True)
            (bots.parent / "config.toml").write_text("[server]\nname='home'\n[memory]\nserver='off'\n")
            for name, policy, avatar in [
                ("chief", "public", "orbit"),
                ("hidden", "private", "blink"),
            ]:
                text = f"instructions='fixture'\ncontact='{policy}'\n"
                if settings and name == "chief":
                    text += f"id='{bot_id}'\navatar_still='avatars/poster.png'\n"
                    original = text
                if version == "124" and not settings:
                    text += f"avatar='{avatar}'\n"
                (bots / f"{name}.toml").write_text(text)
        socket = home / "run/botd/server.sock"
        daemon = subprocess.Popen(args, env=env)
        try:
            for _ in range(600):
                if daemon.poll() is not None:
                    raise RuntimeError("botd stopped during startup")
                if socket.exists():
                    break
                time.sleep(0.1)
            else:
                raise TimeoutError("botd did not open its socket")
            for language in languages:
                folder, command = commands[language]
                print(version, language, flush=True)
                subprocess.run(
                    command,
                    cwd=ROOT / folder,
                    check=True,
                    timeout=300,
                    env=dict(
                        os.environ,
                        CONTACT_SOCKET=str(socket),
                        CONTACT_VERSION=version,
                        SETTINGS_BOT=bot_id if settings else "",
                    ),
                )
                if settings and version != "old":
                    if (bots / "chief.toml").read_text().strip() != original.strip():
                        raise RuntimeError("Unexpected changes to the disposable fixture")
        finally:
            if daemon.poll() is None:
                daemon.terminate()
                daemon.wait(timeout=30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("version", choices=("old", "122", "124", "127", "128", "132"))
    parser.add_argument("languages", nargs="*")
    parser.add_argument("--settings", action="store_true")
    options = parser.parse_args()
    if options.settings and options.version == "122":
        parser.error("Use old or 124 to test unsupported settings")
    if not options.settings and options.version in ("127", "128", "132"):
        parser.error("Use --settings with 127, 128 or 132")
    run(options.binary, options.version, options.languages or COMMANDS, options.settings)
