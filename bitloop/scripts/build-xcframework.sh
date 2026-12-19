#!/usr/bin/env bash
# Builds what the Swift package at the repository's root needs: the
# XCFramework bitloop/build/BitloopFFI.xcframework, and the generated
# bindings in bitloop/swift/Sources/Bitloop/Generated. Both are ignored by
# git. macOS with Xcode only.
#
# Slices: iPhone (arm64), the iOS simulator on Apple silicon (arm64), and
# macOS on Apple silicon (arm64), for `swift test`.
set -euo pipefail

cd "$(dirname "$0")/.."

export IPHONEOS_DEPLOYMENT_TARGET=15.0
export MACOSX_DEPLOYMENT_TARGET=12.0

targets=(aarch64-apple-ios aarch64-apple-ios-sim aarch64-apple-darwin)
rustup target add "${targets[@]}"
for target in "${targets[@]}"; do
    cargo build --locked --release --lib --target "$target"
done

lib=libbitloop_ffi.a
scripts/swift-bindings.sh "target/aarch64-apple-darwin/release/$lib"

headers=build/headers
rm -rf "$headers" build/BitloopFFI.xcframework
mkdir -p "$headers"
cp build/swift/BitloopFFI.h build/swift/module.modulemap "$headers/"

args=()
for target in "${targets[@]}"; do
    args+=(-library "target/$target/release/$lib" -headers "$headers")
done
xcodebuild -create-xcframework "${args[@]}" -output build/BitloopFFI.xcframework

generated=swift/Sources/Bitloop/Generated
mkdir -p "$generated"
cp build/swift/Bitloop.swift "$generated/"
echo "Built bitloop/build/BitloopFFI.xcframework and bitloop/$generated/Bitloop.swift"
