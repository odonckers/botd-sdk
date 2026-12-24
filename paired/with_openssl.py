"""Run a Blood build with explicit OpenSSL 3 compiler and linker search paths."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main(command):
    prefix = os.environ.get("OPENSSL_PREFIX")
    if not prefix and sys.platform == "darwin":
        if not shutil.which("brew"):
            sys.exit("Set OPENSSL_PREFIX to the OpenSSL 3 installation directory.")
        prefix = subprocess.check_output(["brew", "--prefix", "openssl@3"], text=True).strip()
    if not prefix:
        return subprocess.call(command)

    root = Path(prefix).absolute()
    include, lib = root / "include", root / "lib"
    if not (include / "openssl/err.h").is_file() or not lib.is_dir():
        sys.exit(f"Expected include/openssl/err.h and lib under {root}")
    compiler = shutil.which(os.environ.get("BLOOD_CC") or "clang")
    if not compiler:
        sys.exit("Set BLOOD_CC to the path of Clang 16 or newer.")

    # Blood invokes the compiler with a restricted environment. Bake the paths
    # into argv and leave the package manifest and compiler installation alone.
    with tempfile.TemporaryDirectory(prefix="paired-cc-") as directory:
        wrapper = Path(directory) / "clang"
        cc = shlex.quote(os.path.abspath(compiler))
        inc = shlex.quote(f"-I{include}")
        libs = shlex.quote(f"-L{lib}")
        wrapper.write_text(
            "#!/bin/sh\n"
            "for arg do\n"
            f'  case "$arg" in -c|-E|-S) exec {cc} {inc} "$@" ;; esac\n'
            "done\n"
            f'exec {cc} {inc} {libs} "$@"\n'
        )
        wrapper.chmod(0o700)
        env = dict(os.environ, BLOOD_CC=str(wrapper), PATH=f"{root}/bin:{os.environ['PATH']}")
        return subprocess.call(command, env=env)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python3 with_openssl.py blood build ...")
    sys.exit(main(sys.argv[1:]))
