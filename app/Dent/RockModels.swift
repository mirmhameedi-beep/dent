import Foundation

enum API {
    static let baseURL = URL(string: "https://dent-rock.onrender.com")!
}

enum RockGrid {
    static let densityL = 72
    static let densityCount = densityL * densityL * densityL
    static let densityBytes = densityCount * 4
    static let colorL = 192
    static let colorBytes = colorL * colorL * colorL * 4
    static let normalL = 192
    static let normalBytes = normalL * normalL * normalL * 4
    static let defaultL0: Int64 = 1_000_000_000
    static let permittedTools = [1, 100, 1000]
    static let defaultISO = 120.0
    static let defaultOrigin = [-1.05000305, -1.05000305, -1.05000305]
    static let defaultSpan = [2.10000610, 2.10000610, 2.10000610]
}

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

    enum CodingKeys: String, CodingKey {
        case u, v, w
        case toolK = "tool_k"
        case originWorld = "origin_world"
        case dirWorld = "dir_world"
    }

    var hasPairedWorldRay: Bool {
        originWorld.count == 3 && dirWorld.count == 3
    }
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

struct PreviewMeta: Equatable {
    var ok: Bool
    var strikesEnabled: Bool
    var l0: Int64
    var lifeRemaining: Int64?
    var stateVersion: Int64?
    var pollMs: Int
    var colorAsset: String?
    var normalAsset: String?
    var detailAsset: String?
}

struct StoneSnapshot: Equatable {
    var lifeRemaining: Int64
    var lifeSpent: Int64?
    var l0: Int64
    var stateVersion: Int64
    var completed: Bool
}

struct StrikeAimResponse: Equatable {
    var ok: Bool
    var applied: Bool
    var idempotentReplay: Bool
    var reason: String?
    var lifeRemaining: Int64?
    var lifeSpent: Int64?
    var l0: Int64?
    var stateVersion: Int64?
    var completed: Bool
    var displayMarks: [RockMark]?
    var clientStrikeUUID: String?
}

struct MarksSnapshot: Equatable {
    var marks: [RockMark]
}

struct WallEntry: Equatable, Identifiable {
    var publicId: String
    var strikeCount: Int
    var dentCount: Int
    var lastContributionAt: String

    var id: String { publicId }
}

struct WallSnapshot: Equatable {
    var ok: Bool
    var limit: Int
    var contributorCount: Int
    var unattributedStrikes: Int
    var entries: [WallEntry]
}

struct DensityVolume: Equatable {
    var values: [Float]
    var version: Int64
    var epoch: String
    var lifeRemaining: Int64?
    var gridL: Int
}

struct DensityDelta: Equatable {
    var indices: [UInt32]
    var values: [Float]
    var version: Int64
    var lifeRemaining: Int64?
}

enum DensitySyncResult: Equatable {
    case unchanged
    case updated
    case retryLater
    case failed
}

struct ColorMeta: Equatable {
    var gridL: Int
    var byteLength: Int
}

struct NormalMeta: Equatable {
    var gridL: Int
    var byteLength: Int
}
