import Foundation

/// Bundled frozen Option A display assets. Density here is genesis fallback only;
/// live play uses the store density after the physical-rock host responds.
enum RockGenesisAssets {
    static let densityName = "dent_density_f32"
    static let colorName = "dent_color_rgba8"
    static let normalName = "dent_normal_rgba8"
    static let detailName = "detail"
    static let colorGridL = 192
    static let colorByteCount = 192 * 192 * 192 * 4
    static let normalGridL = 192
    static let normalByteCount = 192 * 192 * 192 * 4

    static func densityFloats() -> [Float] {
        guard let data = data(name: densityName, ext: "bin"),
              data.count == VolumeMeta.frozenGenesis.densityByteCount
        else { return [] }
        return data.withUnsafeBytes { raw in
            Array(raw.bindMemory(to: Float.self))
        }
    }

    static func colorVolume() -> Data? {
        guard let data = data(name: colorName, ext: "bin"), data.count == colorByteCount else { return nil }
        return data
    }

    static func normalVolume() -> Data? {
        guard let data = data(name: normalName, ext: "bin"), data.count == normalByteCount else { return nil }
        return data
    }

    static func detailPNG() -> Data? {
        data(name: detailName, ext: "png")
    }

    @MainActor
    static func displayMeta(_ store: DentStore) -> VolumeMeta {
        if let meta = store.volumeMeta, meta.isUsable { return meta }
        return .frozenGenesis
    }

    @MainActor
    static func displayDensity(_ store: DentStore) -> [Float] {
        let meta = displayMeta(store)
        if store.density.count == meta.densityCount { return store.density }
        return densityFloats()
    }

    @MainActor
    static func displayColor(_ store: DentStore) -> Data? {
        store.colorVolume ?? colorVolume()
    }

    /// Display-only Tripo normals. Store fetch is not wired yet; bundled genesis is the compile-safe path.
    @MainActor
    static func displayNormal(_ store: DentStore) -> Data? {
        _ = store
        return normalVolume()
    }

    @MainActor
    static func displayDetail(_ store: DentStore) -> Data? {
        store.detailPNG ?? detailPNG()
    }

    private static func data(name: String, ext: String) -> Data? {
        let bundle = Bundle.main
        let urls = [
            bundle.url(forResource: name, withExtension: ext),
            bundle.url(forResource: name, withExtension: ext, subdirectory: "RockAssets"),
        ]
        for url in urls {
            if let url, let data = try? Data(contentsOf: url) { return data }
        }
        return nil
    }
}
