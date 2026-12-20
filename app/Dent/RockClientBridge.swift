import Foundation

/// Compile-time adapter so this branch builds against the current sphere DentStore.
/// Parent integration: replace these reads with the published store fields
/// (`lifeRemaining`, `l0`, `marks`, `density`, `densityEpoch`, `volumeMeta`,
/// `colorVolume`, `detailPNG`, `selectedToolK`, `setTool`, `enqueueStrike`, `syncDensity`,
/// `strikesEnabled`, `strikeStatus`, `displayLifeSpent`).
///
/// This adapter never calls HTTP and never strikes the live rock.
@MainActor
enum RockClientBridge {
    static func lifeRemaining(_ store: DentStore) -> Int64 { RockLife.l0 }
    static func l0(_ store: DentStore) -> Int64 { RockLife.l0 }
    static func displayLifeSpent(_ store: DentStore) -> Int64 { 0 }
    static func marks(_ store: DentStore) -> [RockMark] { [] }
    static func density(_ store: DentStore) -> [Float] { [] }
    static func densityEpoch(_ store: DentStore) -> String { "" }
    static func volumeMeta(_ store: DentStore) -> VolumeMeta { .frozenGenesis }
    static func colorVolume(_ store: DentStore) -> Data? { nil }
    static func detailPNG(_ store: DentStore) -> Data? { nil }
    static func selectedToolK(_ store: DentStore) -> Int { 1 }
    static func strikesEnabled(_ store: DentStore) -> Bool { false }
    static func strikeStatus(_ store: DentStore) -> String? { nil }

    static func setTool(_ store: DentStore, _ toolK: Int) {
        _ = store
        _ = toolK
    }

    static func enqueueStrike(_ store: DentStore, _ aim: StrikeAim) {
        _ = store
        _ = aim
    }

    static func syncDensity(_ store: DentStore) async {
        _ = store
    }

    /// Live store density when A is integrated; otherwise bundled genesis so the ISO rock can draw.
    static func displayDensity(_ store: DentStore) -> [Float] {
        let live = density(store)
        if live.count == VolumeMeta.frozenGenesis.densityCount { return live }
        return RockGenesisAssets.densityFloats()
    }

    static func displayColor(_ store: DentStore) -> Data? {
        colorVolume(store) ?? RockGenesisAssets.colorVolume()
    }

    static func displayDetail(_ store: DentStore) -> Data? {
        detailPNG(store) ?? RockGenesisAssets.detailPNG()
    }

    static func displayMeta(_ store: DentStore) -> VolumeMeta {
        let meta = volumeMeta(store)
        return meta.isUsable ? meta : .frozenGenesis
    }
}
