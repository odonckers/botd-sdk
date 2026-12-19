#!/usr/bin/env bash
# Generates Bitloop's Swift bindings from a built static library, into
# bitloop/build/swift: Bitloop.swift, BitloopFFI.h and module.modulemap.
# Runs on Linux and macOS.
#
# Usage: scripts/swift-bindings.sh [path/to/libbitloop_ffi.a]
# With no path, it builds the library for this machine first.
set -euo pipefail

if [ $# -gt 0 ]; then
    lib="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
fi
cd "$(dirname "$0")/.."
if [ -z "${lib:-}" ]; then
    cargo build --locked --release --lib
    lib="$PWD/target/release/libbitloop_ffi.a"
fi

out=build/swift
rm -rf "$out"
cargo run --locked --quiet --features bindgen --bin uniffi-bindgen-swift -- \
    --swift-sources --headers --modulemap \
    --module-name BitloopFFI --modulemap-filename module.modulemap \
    "$lib" "$out"
echo "Swift bindings in bitloop/$out"
