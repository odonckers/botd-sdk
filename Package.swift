// swift-tools-version:5.9
// Bitloop, botd's agent loop, for Swift: chat with a model provider
// directly from an iPhone or Mac app. The Rust core is in bitloop/.
//
// Build the XCFramework and the generated bindings first, on macOS:
// bitloop/scripts/build-xcframework.sh. A release will point the binary
// target at the XCFramework attached to the release, by url and checksum,
// and commit the generated bindings at its tag. See bitloop/README.md.

import PackageDescription

let package = Package(
    name: "Bitloop",
    platforms: [.iOS(.v15), .macOS(.v12)],
    products: [
        .library(name: "Bitloop", targets: ["Bitloop"]),
    ],
    targets: [
        .binaryTarget(
            name: "BitloopFFI",
            path: "bitloop/build/BitloopFFI.xcframework"
        ),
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
)
