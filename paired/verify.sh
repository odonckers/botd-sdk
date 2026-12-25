#!/bin/sh
set -eu
cd "$(dirname "$0")"
runner="$PWD/with_openssl.py"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R probe wire workspace.blood package.lock loop.py live.py ../testing/claude "$work/"
cd "$work"
case "${1:-}" in
  --memory) export TEST_MEMORY=1 ;;
  "") unset TEST_MEMORY ;;
  *) echo "usage: sh verify.sh [--memory]" >&2; exit 2 ;;
esac
if [ "$(uname)" = Darwin ] && [ -z "${TEST_MEMORY:-}" ]; then
  service="sh.botd.mac.test.$(uuidgen)"
  sed -i '' "s/sh.botd.mac/$service/g" wire/store.c
  grep -Fq "CFSTR(\"$service\")" wire/store.c
  export TEST_SERVICE="$service"
  echo "Disposable Keychain service $service"
else
  echo "Disposable memory storage"
  cp probe/memory.c wire/store.c
fi
printf "namespace pairprobe\n\npriv fn disposable() -> bool { true }\n" > probe/guard.blood
python3 "$runner" sh -eu <<'VERIFY'
blood pkg fetch
blood check
blood test --engine vm
blood test --engine native
blood build pairprobe.main --release -o ./probe-bin
python3 loop.py ./probe-bin
if [ -n "${BOTD_BIN:-}" ]; then
  python3 live.py ./probe-bin
fi
VERIFY
