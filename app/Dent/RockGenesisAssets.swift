import Foundation

/// Bundled frozen Option A display assets. Density here is genesis fallback only;
/// live play uses the store density once Subagent A publishes it.
enum RockGenesisAssets {
    static let densityName = "dent_density_f32"
    static let colorName = "dent_color_rgba8"
    static let detailName = "detail"
    static let colorGridL = 192
    static let colorByteCount = 192 * 192 * 192 * 4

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

    static func detailPNG() -> Data? {
        data(name: detailName, ext: "png")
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
