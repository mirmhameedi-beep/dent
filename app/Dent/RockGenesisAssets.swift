import CryptoKit
import Foundation

/// Display bytes plus the SHA-256 of those exact bytes. The digest is taken once, when the
/// bytes arrive and off the main thread, so later identity checks never touch the 28 MB again.
struct DisplayAsset: Equatable, Sendable {
    /// `/api/preview-meta` publishes the first 12 hex characters. Anything shorter proves too little.
    static let minimumHashLength = 12

    let data: Data
    let sha256: String

    init(data: Data) {
        self.data = data
        self.sha256 = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    func matches(_ assetHash: String?) -> Bool {
        guard let assetHash, assetHash.count >= Self.minimumHashLength else { return false }
        return sha256.hasPrefix(assetHash.lowercased())
    }

    static func == (lhs: DisplayAsset, rhs: DisplayAsset) -> Bool { lhs.sha256 == rhs.sha256 }
}

/// Everything the app bundle can draw before (or without) the network.
struct RockBundledSet: Sendable {
    var density: [Float] = []
    var color: DisplayAsset?
    var normal: DisplayAsset?
    var detail: DisplayAsset?
}

/// Reads each bundled volume once per loader, off the main thread, and counts what it read.
final class RockBundledLoader: @unchecked Sendable {
    static let shared = RockBundledLoader()

    struct ReadStats: Equatable {
        var reads = 0
        var bytes = 0
        var mainThreadReads = 0
        var mainThreadBytes = 0
    }

    private let lock = NSLock()
    private let read: @Sendable (_ name: String, _ ext: String) -> Data?
    private var recorded = ReadStats()
    private var task: Task<RockBundledSet, Never>?

    init(read: @escaping @Sendable (_ name: String, _ ext: String) -> Data? = RockGenesisAssets.bundledData) {
        self.read = read
    }

    var stats: ReadStats {
        lock.lock()
        defer { lock.unlock() }
        return recorded
    }

    func load() async -> RockBundledSet {
        await sharedTask().value
    }

    private func sharedTask() -> Task<RockBundledSet, Never> {
        lock.lock()
        defer { lock.unlock() }
        if let task { return task }
        let created = Task.detached(priority: .userInitiated) { self.readAll() }
        task = created
        return created
    }

    private func readAll() -> RockBundledSet {
        let density = counted(RockGenesisAssets.densityName, "bin").flatMap { DensityCodec.floats(from: $0) }
        return RockBundledSet(
            density: density ?? [],
            color: volume(RockGenesisAssets.colorName, bytes: RockGenesisAssets.colorByteCount),
            normal: volume(RockGenesisAssets.normalName, bytes: RockGenesisAssets.normalByteCount),
            detail: counted(RockGenesisAssets.detailName, "png").map { DisplayAsset(data: $0) }
        )
    }

    private func volume(_ name: String, bytes: Int) -> DisplayAsset? {
        guard let data = counted(name, "bin"), data.count == bytes else { return nil }
        return DisplayAsset(data: data)
    }

    private func counted(_ name: String, _ ext: String) -> Data? {
        let data = read(name, ext)
        let size = data?.count ?? 0
        lock.lock()
        defer { lock.unlock() }
        recorded.reads += 1
        recorded.bytes += size
        if Thread.isMainThread {
            recorded.mainThreadReads += 1
            recorded.mainThreadBytes += size
        }
        return data
    }
}

/// Bundled frozen Option A display assets. Density here is genesis fallback only;
/// live play uses the store density after the physical-rock host responds.
/// The `display*` functions run on every SwiftUI update, so they only pick between values that
/// are already in memory. They never read files or hash.
enum RockGenesisAssets {
    static let densityName = "dent_density_f32"
    static let colorName = "dent_color_rgba8"
    static let normalName = "dent_normal_rgba8"
    static let detailName = "detail"
    static let colorGridL = 192
    static let colorByteCount = 192 * 192 * 192 * 4
    static let normalGridL = 192
    static let normalByteCount = 192 * 192 * 192 * 4

    @MainActor
    static func displayMeta(_ store: DentStore) -> VolumeMeta {
        if let meta = store.volumeMeta, meta.isUsable { return meta }
        return .frozenGenesis
    }

    /// Density to draw, with a stamp that changes whenever the values may have changed.
    @MainActor
    static func displayDensity(_ store: DentStore) -> (values: [Float], stamp: String) {
        if store.density.count == displayMeta(store).densityCount {
            return (store.density, "store:\(store.densityRevision)")
        }
        let bundled = store.bundled?.density ?? []
        return (bundled, "bundled:\(bundled.count)")
    }

    @MainActor
    static func displayColor(_ store: DentStore) -> DisplayAsset? {
        if let live = store.colorAsset, live.data.count == colorByteCount { return live }
        return store.bundled?.color
    }

    /// Live host normals first, then the bundled genesis volume. Same pattern as colour.
    @MainActor
    static func displayNormal(_ store: DentStore) -> DisplayAsset? {
        if let live = store.normalAsset, live.data.count == normalByteCount { return live }
        return store.bundled?.normal
    }

    @MainActor
    static func displayDetail(_ store: DentStore) -> DisplayAsset? {
        store.detailAsset ?? store.bundled?.detail
    }

    @Sendable
    static func bundledData(name: String, ext: String) -> Data? {
        let bundle = Bundle.main
        let urls = [
            bundle.url(forResource: name, withExtension: ext),
            bundle.url(forResource: name, withExtension: ext, subdirectory: "RockAssets"),
        ]
        for url in urls {
            if let url, let data = try? Data(contentsOf: url, options: .mappedIfSafe) { return data }
        }
        return nil
    }
}
