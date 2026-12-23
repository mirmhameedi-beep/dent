import Foundation

@MainActor
final class DentStore: ObservableObject {
    static let defaultRetryDelay: TimeInterval = 2
    static let retryDelayCap: TimeInterval = 60

    @Published var lifeRemaining: Int64 = RockGrid.defaultL0
    @Published var l0: Int64 = RockGrid.defaultL0
    @Published var stateVersion: Int64 = 0
    @Published var marks: [RockMark] = []
    @Published var density: [Float] = [] {
        didSet { densityRevision += 1 }
    }
    @Published var densityEpoch: String?
    @Published var volumeMeta: VolumeMeta?
    /// Verified downloads that differ from the bundled volumes. Nil means the bundled bytes are current.
    @Published private(set) var colorAsset: DisplayAsset?
    @Published private(set) var normalAsset: DisplayAsset?
    @Published private(set) var detailAsset: DisplayAsset?
    @Published private(set) var bundled: RockBundledSet?
    @Published var selectedToolK: Int = 1
    @Published var reachable = true
    @Published var pendingCount = 0
    @Published var queueIsFull = false
    @Published var rejection: String?
    @Published var stoneComplete = false
    @Published var coolingDown = false
    @Published var strikeStatus: String?
    @Published var strikesEnabled = false
    @Published var pollMs: Int = 4000
    @Published var densityReady = false
    @Published var wall: WallSnapshot?
    @Published var wallError: String?

    var colorVolume: Data? { colorAsset?.data }
    var normalVolume: Data? { normalAsset?.data }
    var detailPNG: Data? { detailAsset?.data }

    /// Counts density writes. `stateVersion` cannot stand in for this: `loadStone` moves it to the
    /// tip before the matching delta lands, so a version-keyed upload would keep the old surface.
    private(set) var densityRevision = 0

    var displayLifeSpent: Int64 {
        if let spent = lifeSpentFromServer { return max(0, spent) }
        return max(0, l0 - lifeRemaining)
    }

    private(set) var mac: String
    var retryDelayStart: TimeInterval = DentStore.defaultRetryDelay

    private let api: RockAPI
    private let pendingStore: PendingStrikeStore
    private let bundledLoader: RockBundledLoader
    private var flushInFlight = false
    private var flushTask: Task<Void, Never>?
    private var flushAgain = false
    private var retryTask: Task<Void, Never>?
    private var nextRetryAt = Date.distantPast
    private var backoff: TimeInterval = 0
    private var backgroundStopped = false
    private var retryEpoch = 0
    private var densitySyncChain: Task<Void, Never> = Task {}
    private var densityLoaded = false
    private var loadedDensityVersion: Int64 = 0
    private var colorAssetHash: String?
    private var normalAssetHash: String?
    private var detailAssetHash: String?
    private var lifeSpentFromServer: Int64?
    private var previewMetaLoaded = false

    private enum DisplayKind {
        case color, normal, detail
    }
    /// Hash whose download last failed, per volume. Polling skips it so a bad asset cannot
    /// pull 28 MB every few seconds; an explicit refresh tries again.
    private var failedAssetHash: [DisplayKind: String] = [:]

    init(
        baseURL: URL = API.baseURL,
        session: URLSession = RockSession.make(),
        pendingStore: PendingStrikeStore = PendingStrikeStore(),
        bundledLoader: RockBundledLoader = .shared
    ) {
        self.api = RockAPI(baseURL: baseURL, session: session)
        self.pendingStore = pendingStore
        self.bundledLoader = bundledLoader
        self.mac = DeviceID.load()
        pendingCount = pendingStore.count
    }

    /// Publishes all bundled volumes together so the rock never flashes a half-loaded look.
    func loadBundledAssets() async {
        guard bundled == nil else { return }
        let loaded = await bundledLoader.load()
        if bundled == nil { bundled = loaded }
    }

    func refresh() async {
        async let bundledReady: Void = loadBundledAssets()
        await loadPreviewMeta()
        await loadHealth()
        await loadStone()
        await loadVolumeMeta()
        await syncDensity()
        await loadMarks()
        await loadWall()
        await bundledReady
        await loadDisplayAssets(retryFailed: true)
        await flushPending()
    }

    func pollSharedRock() async {
        await loadPreviewMeta()
        await loadStone()
        await syncDensity()
        await loadMarks()
        await loadWall()
        await flushPending()
        await loadDisplayAssets(retryFailed: false)
    }

    func setTool(_ k: Int) {
        guard RockGrid.permittedTools.contains(k) else { return }
        selectedToolK = k
    }

    func enqueueStrike(_ aim: StrikeAim) {
        guard !stoneComplete else { return }
        if previewMetaLoaded && !strikesEnabled {
            strikeStatus = "Strikes are paused on this host. Nothing was spent."
            return
        }
        pendingCount = pendingStore.count
        var frozen = aim
        if !RockGrid.permittedTools.contains(frozen.toolK) {
            frozen.toolK = selectedToolK
        }
        guard frozen.hasPairedWorldRay else {
            rejection = "Strike aim needs origin_world and dir_world together"
            strikeStatus = "Tap the visible rock surface. Nothing was spent."
            return
        }
        let pending = PendingStrike(aim: frozen, contributorId: mac)
        guard pendingStore.append(pending) else {
            queueIsFull = true
            return
        }
        queueIsFull = false
        pendingCount = pendingStore.count
        strikeStatus = "Queued — waiting for the rock"
        startFlush()
    }

    func syncDensity() async {
        let previous = densitySyncChain
        let task = Task { @MainActor in
            await previous.value
            await self.syncDensityNow()
        }
        densitySyncChain = task
        await task.value
    }

    func flushPending() async {
        await flushPending(requiredRetryEpoch: nil)
    }

    private func flushPending(requiredRetryEpoch: Int?) async {
        if let requiredRetryEpoch, requiredRetryEpoch != retryEpoch { return }
        pendingCount = pendingStore.count
        guard !flushInFlight, !stoneComplete, pendingCount > 0, Date() >= nextRetryAt else { return }
        flushInFlight = true
        defer { flushInFlight = false }
        while !stoneComplete, pendingCount > 0, Date() >= nextRetryAt, !Task.isCancelled {
            if let requiredRetryEpoch, requiredRetryEpoch != retryEpoch { return }
            var progressed = false
            for pending in pendingStore.strikes() {
                if let requiredRetryEpoch, requiredRetryEpoch != retryEpoch { return }
                let outcome = await post(pending)
                switch outcome {
                case .acked(let payload):
                    await acknowledge(pending.id, payload)
                    progressed = true
                case .rejected:
                    reject(pending.id)
                    progressed = true
                case .complete:
                    completeStone(pending.id)
                    return
                case .throttled:
                    reachable = true
                    strikeStatus = "Too fast — wait and retry. Nothing was spent."
                    scheduleRetry()
                    return
                case .transient:
                    reachable = false
                    strikeStatus = "Rock host is waking or unreachable — queued strikes retry shortly"
                    scheduleRetry()
                    return
                }
            }
            if !progressed { break }
        }
    }

    func stopBackgroundWork() {
        backgroundStopped = true
        retryEpoch += 1
        flushTask?.cancel()
        flushTask = nil
        flushAgain = false
        retryTask?.cancel()
        retryTask = nil
        coolingDown = false
        nextRetryAt = .distantPast
        backoff = 0
    }

    private func startFlush() {
        guard !backgroundStopped else { return }
        guard flushTask == nil else {
            flushAgain = true
            return
        }
        flushTask = Task { [weak self] in
            await self?.drainFlushes()
        }
    }

    private func drainFlushes() async {
        while !Task.isCancelled, !backgroundStopped {
            await flushPending()
            guard !Task.isCancelled, !backgroundStopped else { break }
            if flushAgain {
                flushAgain = false
            } else {
                break
            }
        }
        flushTask = nil
    }

    private func loadPreviewMeta() async {
        do {
            let meta = try await api.previewMeta()
            reachable = true
            if meta.ok {
                strikesEnabled = meta.strikesEnabled
                previewMetaLoaded = true
            }
            if meta.pollMs > 0 { pollMs = meta.pollMs }
            if meta.l0 > 0 { l0 = meta.l0 }
            if let remaining = meta.lifeRemaining {
                applyLife(remaining: remaining, spent: nil, l0: meta.l0, version: meta.stateVersion, completed: remaining <= 0)
            } else if let version = meta.stateVersion {
                stateVersion = max(stateVersion, version)
            }
            colorAssetHash = meta.colorAsset
            normalAssetHash = meta.normalAsset
            detailAssetHash = meta.detailAsset
        } catch {
            reachable = false
        }
    }

    private func loadHealth() async {
        do {
            let health = try await api.health()
            reachable = true
            if let remaining = health.lifeRemaining {
                applyLife(remaining: remaining, spent: nil, l0: health.l0, version: health.stateVersion, completed: remaining <= 0)
            }
            if let l0 = health.l0, l0 > 0 { self.l0 = l0 }
        } catch {
            // preview-meta / stone remain the primary life sources
        }
    }

    private func loadStone() async {
        do {
            let stone = try await api.stone()
            reachable = true
            applyLife(
                remaining: stone.lifeRemaining,
                spent: stone.lifeSpent,
                l0: stone.l0,
                version: stone.stateVersion,
                completed: stone.completed
            )
        } catch {
            reachable = false
        }
    }

    private func loadVolumeMeta() async {
        do {
            volumeMeta = try await api.volumeMeta()
            reachable = true
        } catch {
            if volumeMeta == nil {
                volumeMeta = .frozenGenesis
            }
        }
    }

    func loadWall() async {
        do {
            wall = try await api.wall()
            wallError = nil
            reachable = true
        } catch {
            if wall == nil {
                wallError = "The Wall is unavailable right now."
            }
        }
    }

    private func loadMarks() async {
        do {
            let snapshot = try await api.marks()
            marks = snapshot.marks
            reachable = true
        } catch {
            // Keep the last shared tip; do not invent local scars.
        }
    }

    private func loadDisplayAssets(retryFailed: Bool) async {
        await loadBundledAssets()
        await syncDisplayAsset(.color, assetHash: colorAssetHash, retryFailed: retryFailed)
        await syncDisplayAsset(.normal, assetHash: normalAssetHash, retryFailed: retryFailed)
        await syncDisplayAsset(.detail, assetHash: detailAssetHash, retryFailed: retryFailed)
    }

    /// Display-only: any failure keeps what is on screen and never touches density.
    private func syncDisplayAsset(_ kind: DisplayKind, assetHash: String?, retryFailed: Bool) async {
        // Without a published hash there is nothing to verify a download against, so nothing is
        // fetched and the bundled (or last verified) volume stays. A later poll that does carry
        // a hash picks up any difference.
        guard let assetHash, !assetHash.isEmpty else { return }
        let (bundledAsset, downloaded) = displayAssets(kind)
        if bundledAsset?.matches(assetHash) == true {
            if downloaded != nil { setDownloaded(nil, kind) }
            return
        }
        if downloaded?.matches(assetHash) == true { return }
        if !retryFailed, failedAssetHash[kind] == assetHash { return }
        do {
            setDownloaded(try await fetchDisplayAsset(kind, assetHash: assetHash), kind)
            failedAssetHash[kind] = nil
        } catch {
            failedAssetHash[kind] = assetHash
        }
    }

    private func fetchDisplayAsset(_ kind: DisplayKind, assetHash: String) async throws -> DisplayAsset {
        switch kind {
        case .color:
            let meta = try await api.colorMeta()
            return try await api.colorVolume(
                assetHash: assetHash,
                expectedBytes: meta.byteLength > 0 ? meta.byteLength : RockGrid.colorBytes
            )
        case .normal:
            let meta = try await api.normalMeta()
            return try await api.normalVolume(
                assetHash: assetHash,
                expectedBytes: meta.byteLength > 0 ? meta.byteLength : RockGrid.normalBytes
            )
        case .detail:
            return try await api.detailPNG(assetHash: assetHash)
        }
    }

    private func displayAssets(_ kind: DisplayKind) -> (bundled: DisplayAsset?, downloaded: DisplayAsset?) {
        switch kind {
        case .color: return (bundled?.color, colorAsset)
        case .normal: return (bundled?.normal, normalAsset)
        case .detail: return (bundled?.detail, detailAsset)
        }
    }

    private func setDownloaded(_ asset: DisplayAsset?, _ kind: DisplayKind) {
        switch kind {
        case .color: colorAsset = asset
        case .normal: normalAsset = asset
        case .detail: detailAsset = asset
        }
    }

    private func syncDensityNow() async {
        let gridL = volumeMeta?.gridL ?? RockGrid.densityL
        let expectedCount = gridL * gridL * gridL
        if densityLoaded, density.count == expectedCount, let epoch = densityEpoch, !epoch.isEmpty {
            do {
                let response = try await api.delta(since: loadedDensityVersion, epoch: epoch)
                switch response.status {
                case 204:
                    reachable = true
                    return
                case 200:
                    if applyDelta(response, expectedCount: expectedCount) {
                        reachable = true
                        return
                    }
                    // malformed body: fall through to a full download
                case 410:
                    break
                case 429:
                    reachable = true
                    return
                default:
                    if response.status >= 500 {
                        reachable = false
                        return
                    }
                    if response.status == 422 {
                        return
                    }
                    reachable = false
                    return
                }
            } catch {
                reachable = false
                return
            }
        }

        do {
            let live = try await api.liveDensity()
            density = live.values
            loadedDensityVersion = live.version
            densityEpoch = live.epoch
            densityLoaded = true
            densityReady = true
            if live.version >= stateVersion {
                stateVersion = live.version
            }
            if let remaining = live.lifeRemaining {
                applyLife(remaining: remaining, spent: nil, l0: l0, version: live.version, completed: remaining <= 0)
            }
            reachable = true
            return
        } catch {
            reachable = false
        }

        if !densityLoaded {
            if let fallback = try? await api.staticDensity() {
                // Genesis may draw the rock, but taps stay blocked until live density is ready.
                density = fallback
                densityLoaded = true
                densityReady = false
                densityEpoch = nil
            }
        }
    }

    private func applyDelta(_ response: RockHTTPResponse, expectedCount: Int) -> Bool {
        guard let count = response.intHeader("X-Dent-Delta-Count"),
              let version = response.int64Header("X-Dent-State-Version"),
              let decoded = DensityCodec.delta(from: response.data, count: count),
              version >= loadedDensityVersion else {
            return false
        }
        guard decoded.indices.allSatisfy({ Int($0) < expectedCount && Int($0) < density.count }) else {
            return false
        }
        var patched = density
        for i in 0..<count {
            patched[Int(decoded.indices[i])] = decoded.values[i]
        }
        density = patched
        if version >= stateVersion {
            stateVersion = version
        }
        loadedDensityVersion = version
        if let remaining = response.int64Header("X-Dent-Life-Remaining") {
            applyLife(remaining: remaining, spent: nil, l0: l0, version: version, completed: remaining <= 0)
        }
        return true
    }

    private func applyLife(remaining: Int64, spent: Int64?, l0 newL0: Int64?, version: Int64?, completed: Bool) {
        // A slower earlier response must not rewind life or state_version.
        if let version, version < stateVersion { return }
        if let newL0, newL0 > 0 { l0 = newL0 }
        lifeRemaining = remaining
        lifeSpentFromServer = spent ?? max(0, l0 - remaining)
        if let version { stateVersion = max(stateVersion, version) }
        if completed || remaining <= 0 {
            stoneComplete = true
        }
    }

    private func acknowledge(_ id: UUID, _ payload: StrikeAimResponse) async {
        pendingStore.removeAll(ids: [id])
        pendingCount = pendingStore.count
        reachable = true
        rejection = nil
        if pendingCount < PendingStrikeStore.capacity {
            queueIsFull = false
        }
        backoff = 0
        nextRetryAt = .distantPast
        coolingDown = false

        if let remaining = payload.lifeRemaining {
            applyLife(
                remaining: remaining,
                spent: payload.lifeSpent,
                l0: payload.l0,
                version: payload.stateVersion,
                completed: payload.completed || remaining <= 0
            )
        }

        // Scars and density change only after the server confirms applied.
        // An idempotent replay is already on the tip: refresh shared state, spend nothing extra.
        if payload.applied {
            if let display = payload.displayMarks {
                marks = display
            } else {
                await loadMarks()
            }
            await syncDensity()
            await loadWall()
            strikeStatus = "Strike landed"
        } else if payload.idempotentReplay {
            await loadMarks()
            await syncDensity()
            await loadWall()
            strikeStatus = "Already recorded — nothing extra was spent"
        } else {
            let reason = payload.reason?.replacingOccurrences(of: "_", with: " ") ?? "no change"
            strikeStatus = "No change (\(reason)). Nothing was spent."
        }
    }

    private func reject(_ id: UUID) {
        pendingStore.removeAll(ids: [id])
        pendingCount = pendingStore.count
        pendingStore.recordRejection()
        let count = pendingStore.rejectedCount
        rejection = count == 1 ? "1 strike was rejected by the server" : "\(count) strikes were rejected by the server"
        strikeStatus = "That strike wasn't valid. Nothing was spent."
    }

    private func completeStone(_ id: UUID) {
        pendingStore.removeAll(ids: [id])
        pendingCount = pendingStore.count
        stoneComplete = true
        reachable = true
        coolingDown = false
        retryTask?.cancel()
        retryTask = nil
        strikeStatus = "The rock is complete"
    }

    private func scheduleRetry() {
        guard !backgroundStopped else { return }
        backoff = backoff == 0 ? retryDelayStart : min(backoff * 2, Self.retryDelayCap)
        nextRetryAt = Date().addingTimeInterval(backoff)
        coolingDown = true
        retryTask?.cancel()
        let epoch = retryEpoch
        retryTask = Task { [weak self, delay = backoff, epoch] in
            do {
                try await Task.sleep(for: .seconds(delay))
            } catch {
                return
            }
            guard let self, !Task.isCancelled, !self.backgroundStopped, self.retryEpoch == epoch else { return }
            self.coolingDown = false
            await self.flushPending(requiredRetryEpoch: epoch)
        }
    }

    private enum Submission {
        case acked(StrikeAimResponse)
        case rejected
        case complete
        case throttled
        case transient
    }

    private func post(_ pending: PendingStrike) async -> Submission {
        guard UUID(uuidString: pending.id.uuidString) != nil else { return .rejected }
        guard pending.aim.hasPairedWorldRay else { return .rejected }
        do {
            let response = try await api.strikeAim(pending)
            switch response.status {
            case 200...299:
                guard let payload = RockAPI.decodeStrike(response.data) else { return .transient }
                return .acked(payload)
            case 400, 413, 422:
                return .rejected
            case 410:
                return .complete
            case 429:
                return .throttled
            default:
                return .transient
            }
        } catch {
            return .transient
        }
    }
}
