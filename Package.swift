// swift-tools-version:5.9
// Two Swift products, independent of each other:
//
// - BotdClient, a client for botd's wire protocol: pair a phone with botd
//   over TCP and TLS, then follow its bots and threads and send them
//   work. Its sources are in swift/.
// - Bitloop, botd's agent loop: chat with a model provider directly from
//   an iPhone or Mac app. The Rust core is in bitloop/. Build the
//   XCFramework and the generated bindings first, on macOS:
//   bitloop/scripts/build-xcframework.sh. A release will point the binary
//   target at the XCFramework attached to the release, by url and
//   checksum, and commit the generated bindings at its tag. See
//   bitloop/README.md. Until the XCFramework is built, the package leaves
//   Bitloop out, so BotdClient builds without Rust.

import Foundation
import PackageDescription

let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let bitloopFramework = "bitloop/build/BitloopFFI.xcframework"
let hasBitloop = FileManager.default.fileExists(atPath: root.appendingPathComponent(bitloopFramework).path)

var products: [Product] = [
    .library(name: "BotdClient", targets: ["BotdClient"]),
]
var dependencies: [Package.Dependency] = []
var clientDependencies: [Target.Dependency] = []
#if os(Linux)
    // CryptoKit's API for Linux, where the client's unit tests also run.
    // Apple platforms use CryptoKit itself.
    dependencies.append(.package(url: "https://github.com/apple/swift-crypto.git", "3.0.0"..<"5.0.0"))
    clientDependencies.append(.product(name: "Crypto", package: "swift-crypto"))
#endif

var targets: [Target] = [
    .target(
        name: "BotdClient",
        dependencies: clientDependencies,
        path: "swift/Sources/BotdClient"
    ),
    .testTarget(
        name: "BotdClientTests",
        dependencies: ["BotdClient"],
        path: "swift/Tests/BotdClientTests"
    ),
]

if hasBitloop {
    products.append(.library(name: "Bitloop", targets: ["Bitloop"]))
    targets += [
        .binaryTarget(name: "BitloopFFI", path: bitloopFramework),
        .target(
            name: "Bitloop",
            dependencies: ["BitloopFFI"],
            path: "bitloop/swift/Sources/Bitloop",
            linkerSettings: [
                .linkedFramework("CoreFoundation"),
                .linkedFramework("Security"),
                .linkedFramework("SystemConfiguration"),
            ]
        ),
        .testTarget(
            name: "BitloopTests",
            dependencies: ["Bitloop"],
            path: "bitloop/swift/Tests/BitloopTests"
        ),
    ]
}

let package = Package(
    name: "BotdSDK",
    platforms: [.iOS(.v15), .macOS(.v12)],
    products: products,
    dependencies: dependencies,
    targets: targets
)
