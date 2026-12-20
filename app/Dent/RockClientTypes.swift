import Foundation

/// Shared client types for the physical-rock iOS view.
/// Parent integration: Subagent A is expected to publish the same names from DentStore.
/// If both land, keep a single definition.

struct RockMark: Equatable, Codable {
    var x: Double
    var y: Double
    var z: Double
    var rd: Double
}

struct StrikeAim: Equatable, Codable {
    var u: Double
    var v: Double
    var w: Double
    var toolK: Int
    var originWorld: [Double]
    var dirWorld: [Double]
}

struct VolumeMeta: Equatable {
    var gridL: Int
    var origin: [Double]
    var span: [Double]
    var isoLevel: Double

    static let frozenGenesis = VolumeMeta(
        gridL: 72,
        origin: [-1.0500030517578125, -1.0500030517578125, -1.0500030517578125],
        span: [2.100006103515625, 2.100006103515625, 2.100006103515625],
        isoLevel: 120
    )

    var isUsable: Bool {
        gridL > 1 && origin.count == 3 && span.count == 3 && span.allSatisfy { $0 > 0 }
    }

    var densityCount: Int { gridL * gridL * gridL }
    var densityByteCount: Int { densityCount * MemoryLayout<Float>.size }
}

struct RockIsoHit: Equatable {
    var u: Double
    var v: Double
    var w: Double
    var originWorld: [Double]
    var dirWorld: [Double]
    var point: [Double]
}

enum RockLife {
    static let l0: Int64 = 1_000_000_000
}
