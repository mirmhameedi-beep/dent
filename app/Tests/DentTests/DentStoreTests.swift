import XCTest
import simd
@testable import Dent

@MainActor
final class DentStoreTests: XCTestCase {
    private var store: DentStore!
    private var queue: PendingStrikeStore!
    private var defaults: UserDefaults!

    override func setUp() async throws {
        MockURLProtocol.reset()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        config.timeoutIntervalForRequest = RockTimeout.request
        config.timeoutIntervalForResource = RockTimeout.resource
        defaults = UserDefaults(suiteName: "test.dent.pending")!
        defaults.removePersistentDomain(forName: "test.dent.pending")
        queue = PendingStrikeStore(defaults: defaults)
        store = await DentStore(
            baseURL: URL(string: "https://api.test")!,
            session: URLSession(configuration: config),
            pendingStore: queue
        )
    }

    override func tearDown() async throws {
        store?.stopBackgroundWork()
    }

    private func sampleAim(
        u: Double = 0.5,
        v: Double = 0.45,
        w: Double = 0.55,
        toolK: Int = 1
    ) -> StrikeAim {
        StrikeAim(
            u: u,
            v: v,
            w: w,
            toolK: toolK,
            originWorld: [0.0, 2.4, 0.0],
            dirWorld: [0.0, -1.0, 0.0]
        )
    }

    private func densityBytes(fill: Float = 120) -> Data {
        DensityCodec.encodeFloats([Float](repeating: fill, count: RockGrid.densityCount))
    }

    private func densityResponse(version: Int, epoch: String = "abc123", life: Int64 = 1_000_000_000, fill: Float = 120) -> MockURLProtocol.MockResponse {
        .binary(
            densityBytes(fill: fill),
            status: 200,
            headers: [
                "X-Dent-Grid-L": "72",
                "X-Dent-State-Version": String(version),
                "X-Dent-Epoch": epoch,
                "X-Dent-Life-Remaining": String(life),
            ]
        )
    }

    private func previewMeta(life: Int64 = 1_000_000_000, version: Int = 0, strikes: Bool = true) -> MockURLProtocol.MockResponse {
        .json([
            "ok": true,
            "strikes_enabled": strikes,
            "L0_lifetime": 1_000_000_000,
            "life_remaining": life,
            "staging_state_version": version,
            "poll_ms": 4000,
            "assets": ["color": "c0ffee", "detail": "d00d"],
        ])
    }

    private func stoneJSON(life: Int64, version: Int, spent: Int64? = nil) -> MockURLProtocol.MockResponse {
        let spentValue = spent ?? (1_000_000_000 - life)
        return .json([
            "life_remaining": life,
            "life_spent": spentValue,
            "L0": 1_000_000_000,
            "state_version": version,
            "completed": life <= 0,
        ])
    }

    private func marksJSON(_ marks: [[String: Any]] = []) -> MockURLProtocol.MockResponse {
        .json(["marks": marks, "mark_count": marks.count])
    }

    private func volumeMetaJSON() -> MockURLProtocol.MockResponse {
        .json([
            "grid_l": 72,
            "origin": [-1.0500030517578125, -1.0500030517578125, -1.0500030517578125],
            "span": [2.100006103515625, 2.100006103515625, 2.100006103515625],
            "iso_level": 120.0,
            "order": "three_data3d_xyz_i_fastest",
        ])
    }

    private func strikeJSON(
        applied: Bool,
        replay: Bool = false,
        life: Int64,
        version: Int,
        uuid: String? = nil,
        marks: [[String: Any]]? = nil
    ) -> MockURLProtocol.MockResponse {
        var payload: [String: Any] = [
            "ok": applied || replay,
            "applied": applied,
            "idempotent_replay": replay,
            "reason": applied ? "accepted" : (replay ? "accepted" : "miss"),
            "after": [
                "life_remaining": life,
                "life_spent": 1_000_000_000 - life,
                "L0": 1_000_000_000,
                "state_version": version,
                "completed": life <= 0,
            ],
        ]
        if let uuid { payload["client_strike_uuid"] = uuid }
        if let marks { payload["display_marks"] = marks }
        return .json(payload)
    }

    private func rockHandler(
        extra: @escaping (URLRequest) -> MockURLProtocol.MockResponse? = { _ in nil }
    ) -> (URLRequest) -> MockURLProtocol.MockResponse? {
        { request in
            if let custom = extra(request) { return custom }
            let path = request.url?.path ?? ""
            switch path {
            case "/api/preview-meta":
                return self.previewMeta()
            case "/api/staging/health":
                return .json(["ok": true, "L0": 1_000_000_000, "life_remaining": 1_000_000_000, "state_version": 0, "tools": [1, 100, 1000]])
            case "/api/staging/stone":
                return self.stoneJSON(life: 1_000_000_000, version: 0)
            case "/api/staging/marks":
                return self.marksJSON()
            case "/api/staging/density":
                return self.densityResponse(version: 0)
            case "/api/staging/delta":
                return .status(204, nil)
            case "/mesh/volume_meta.json":
                return self.volumeMetaJSON()
            case "/mesh/color_meta.json":
                return .json(["grid_l": 192, "byte_length": RockGrid.colorBytes])
            case "/mesh/dent_color_rgba8.bin":
                return .binary(Data(count: 16), status: 200, headers: [:])
            case "/mesh/detail.png":
                return .binary(Data([0x89, 0x50, 0x4E, 0x47]), status: 200, headers: [:])
            case "/mesh/dent_density_f32.bin":
                return .binary(self.densityBytes(), status: 200, headers: [:])
            default:
                return nil
            }
        }
    }

    private func waitUntil(_ condition: @MainActor () -> Bool, timeout: TimeInterval = 5) async {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if condition() { return }
            try? await Task.sleep(for: .milliseconds(20))
        }
    }

    private func strikeBodies() -> [[String: Any]] {
        MockURLProtocol.sentBodies(path: "/api/staging/strike_aim").compactMap { MockURLProtocol.bodyDictionary($0) }
    }

    private func strikeUUIDs() -> [String] {
        strikeBodies().compactMap { $0["client_strike_uuid"] as? String }
    }

    func testTimeoutsSurviveRenderWake() {
        XCTAssertGreaterThanOrEqual(RockTimeout.request, 90)
        XCTAssertGreaterThanOrEqual(RockTimeout.resource, 90)
        let session = RockSession.make()
        XCTAssertGreaterThanOrEqual(session.configuration.timeoutIntervalForRequest, 90)
    }

    func testAPIBaseURLIsPhysicalRockHost() {
        XCTAssertEqual(API.baseURL.absoluteString, "https://dent-rock.onrender.com")
    }

    func testPreviewMetaPopulatesLifeAndStrikes() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/preview-meta" ? self.previewMeta(life: 999_999_990, version: 4) : nil
        }
        await store.refresh()
        XCTAssertTrue(store.strikesEnabled)
        XCTAssertEqual(store.l0, 1_000_000_000)
        XCTAssertEqual(store.lifeRemaining, 999_999_990)
        XCTAssertEqual(store.displayLifeSpent, 10)
        XCTAssertTrue(store.reachable)
        XCTAssertFalse(MockURLProtocol.sentPaths().contains("/wall"))
        XCTAssertFalse(MockURLProtocol.sentPaths().contains("/stone"))
        XCTAssertFalse(MockURLProtocol.sentPaths().contains("/tap"))
    }

    func testStoneSnapshotUpdatesLifeWithoutOptimisticSpend() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/stone" ? self.stoneJSON(life: 999_999_900, version: 7) : nil
        }
        await store.refresh()
        XCTAssertEqual(store.lifeRemaining, 999_999_900)
        XCTAssertEqual(store.stateVersion, 7)
        XCTAssertEqual(store.displayLifeSpent, 100)
        store.enqueueStrike(sampleAim())
        XCTAssertEqual(store.displayLifeSpent, 100)
        XCTAssertEqual(store.lifeRemaining, 999_999_900)
    }

    func testMarksLoadSharedScars() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/marks"
                ? self.marksJSON([["x": 12.5, "y": 8.0, "z": 3.25, "rd": 0.22]])
                : nil
        }
        await store.refresh()
        XCTAssertEqual(store.marks.count, 1)
        XCTAssertEqual(store.marks.first?.rd ?? 0, 0.22, accuracy: 0.0001)
        XCTAssertEqual(store.marks.first?.x ?? 0, 12.5, accuracy: 0.0001)
    }

    func testRefreshNeverRequestsWall() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.refresh()
        XCTAssertFalse(MockURLProtocol.sentPaths().contains { $0.contains("wall") })
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/preview-meta"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/stone"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/marks"))
    }

    func testEnqueueDoesNotPaintScarUntilApplied() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1, marks: [["x": 1, "y": 2, "z": 3, "rd": 0.14]])
                : nil
        }
        await store.refresh()
        XCTAssertEqual(store.marks.count, 0)
        MockURLProtocol.holdRequests = true
        store.enqueueStrike(sampleAim())
        XCTAssertEqual(store.pendingCount, 1)
        XCTAssertEqual(store.marks.count, 0)
        XCTAssertEqual(store.displayLifeSpent, 0)
        await waitUntil { MockURLProtocol.sentPaths().contains("/api/staging/strike_aim") }
        XCTAssertEqual(store.marks.count, 0)
        MockURLProtocol.holdRequests = false
        MockURLProtocol.releaseHolds()
        await waitUntil { self.store.pendingCount == 0 }
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.marks.count, 1)
        XCTAssertEqual(store.lifeRemaining, 999_999_999)
    }

    func testStrikeAimBodyIncludesRequiredUUIDAndFrozenRay() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        store.enqueueStrike(sampleAim(u: 0.2, v: 0.3, w: 0.4, toolK: 100))
        let persisted = queue.strikes().first
        XCTAssertNotNil(persisted)
        XCTAssertEqual(persisted?.aim.originWorld, [0.0, 2.4, 0.0])
        XCTAssertEqual(persisted?.aim.dirWorld, [0.0, -1.0, 0.0])
        await store.flushPending()
        let bodies = strikeBodies()
        XCTAssertEqual(bodies.count, 1)
        let body = bodies[0]
        XCTAssertEqual(RockJSON.double(body["u"]), 0.2)
        XCTAssertEqual(RockJSON.double(body["v"]), 0.3)
        XCTAssertEqual(RockJSON.double(body["w"]), 0.4)
        XCTAssertEqual(RockJSON.int(body["tool_k"]), 100)
        XCTAssertEqual(body["client_strike_uuid"] as? String, persisted?.id.uuidString.lowercased())
        XCTAssertEqual(RockJSON.doubles(body["origin_world"]), [0.0, 2.4, 0.0])
        XCTAssertEqual(RockJSON.doubles(body["dir_world"]), [0.0, -1.0, 0.0])
        XCTAssertNotNil(UUID(uuidString: body["client_strike_uuid"] as? String ?? ""))
    }

    func testQueuedAimIsNotRewrittenByALaterCall() async {
        MockURLProtocol.requestHandler = { _ in nil }
        store.enqueueStrike(sampleAim(u: 0.11, v: 0.22, w: 0.33, toolK: 1))
        let original = queue.strikes().first
        XCTAssertEqual(original?.aim.u, 0.11)
        store.setTool(1000)
        await store.flushPending()
        XCTAssertEqual(queue.strikes().first?.aim.u, 0.11)
        XCTAssertEqual(queue.strikes().first?.aim.toolK, 1)
        XCTAssertEqual(queue.strikes().first?.id, original?.id)
        XCTAssertEqual(queue.strikes().first?.aim.originWorld, [0.0, 2.4, 0.0])
    }

    func testReplayDoesNotSpendASecondDent() async {
        let lifeAfterFirst: Int64 = 999_999_999
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: false, replay: true, life: lifeAfterFirst, version: 1)
                : nil
        }
        store.lifeRemaining = lifeAfterFirst
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.lifeRemaining, lifeAfterFirst)
        XCTAssertEqual(store.displayLifeSpent, 1)
        XCTAssertEqual(store.marks.count, 0)
        XCTAssertEqual(strikeUUIDs().count, 1)
    }

    func testUUIDReusedAfterTimeout() async {
        MockURLProtocol.requestHandler = { request in
            request.url?.path == "/api/staging/strike_aim" ? nil : self.rockHandler()(request)
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 1)
        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        let ids = strikeUUIDs()
        XCTAssertGreaterThanOrEqual(ids.count, 2)
        XCTAssertEqual(Set(ids).count, 1)
    }

    func testUUIDReusedAfter429AndLifeDoesNotMove() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? .status(429, ["detail": "Slow down.", "retry_after": 1])
                : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 1)
        XCTAssertEqual(store.lifeRemaining, 1_000_000_000)
        XCTAssertEqual(store.displayLifeSpent, 0)
        XCTAssertTrue(store.coolingDown)
        XCTAssertTrue(store.reachable)
        XCTAssertEqual(store.marks.count, 0)

        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.lifeRemaining, 999_999_999)
        let ids = strikeUUIDs()
        XCTAssertGreaterThanOrEqual(ids.count, 2)
        XCTAssertEqual(Set(ids).count, 1)
    }

    func testNoRequestsDuringCooldown() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(429, ["detail": "Slow down."]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(strikeUUIDs().count, 1)
        await store.flushPending()
        XCTAssertEqual(strikeUUIDs().count, 1)
        XCTAssertTrue(store.coolingDown)
    }

    func testValidationRejectionRecordedAndNotRetried() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(422, ["detail": "invalid client_strike_uuid"]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(queue.rejectedCount, 1)
        XCTAssertNotNil(store.rejection)
        XCTAssertEqual(store.lifeRemaining, 1_000_000_000)
        XCTAssertEqual(store.marks.count, 0)
        await store.flushPending()
        XCTAssertEqual(strikeUUIDs().count, 1)
        XCTAssertEqual(queue.rejectedCount, 1)
    }

    func testOfflineStrikeIsQueuedAndFlushedLater() async {
        MockURLProtocol.requestHandler = { request in
            request.url?.path == "/api/staging/strike_aim" ? nil : self.rockHandler()(request)
        }
        store.enqueueStrike(sampleAim())
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 1)
        XCTAssertFalse(store.reachable)
        XCTAssertEqual(store.marks.count, 0)

        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.lifeRemaining, 999_999_999)
        XCTAssertTrue(store.reachable)
    }

    func testUUIDSurvivesAppRestart() async {
        let restartDefaults = UserDefaults(suiteName: "test.dent.restart")!
        restartDefaults.removePersistentDomain(forName: "test.dent.restart")
        let restartQueue = PendingStrikeStore(defaults: restartDefaults)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let firstStore = await DentStore(
            baseURL: URL(string: "https://api.test")!,
            session: URLSession(configuration: config),
            pendingStore: restartQueue
        )
        MockURLProtocol.requestHandler = { _ in nil }
        firstStore.enqueueStrike(sampleAim())
        await firstStore.flushPending()
        let originalID = restartQueue.strikes().first?.id
        XCTAssertNotNil(originalID)
        firstStore.stopBackgroundWork()

        let restartedStore = await DentStore(
            baseURL: URL(string: "https://api.test")!,
            session: URLSession(configuration: config),
            pendingStore: restartQueue
        )
        XCTAssertEqual(restartedStore.pendingCount, 1)
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await restartedStore.flushPending()
        XCTAssertEqual(strikeUUIDs().first, originalID?.uuidString.lowercased())
        restartedStore.stopBackgroundWork()
    }

    func testAppliedFalseDoesNotPaintScarOrSpend() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: false, life: 1_000_000_000, version: 0)
                : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.marks.count, 0)
        XCTAssertEqual(store.lifeRemaining, 1_000_000_000)
        XCTAssertEqual(store.displayLifeSpent, 0)
    }

    func testDelta204DoesNotDownloadDensity() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.syncDensity()
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertEqual(store.densityEpoch, "abc123")
        let densityGets = MockURLProtocol.sentPaths().filter { $0 == "/api/staging/density" }.count
        await store.syncDensity()
        XCTAssertEqual(MockURLProtocol.sentPaths().filter { $0 == "/api/staging/density" }.count, densityGets)
        XCTAssertTrue(MockURLProtocol.sentQueries().contains { $0.contains("since=") && $0.contains("epoch=") })
    }

    func testDelta200PatchesLocalVolume() async {
        var servedDelta = false
        MockURLProtocol.requestHandler = rockHandler { request in
            guard request.url?.path == "/api/staging/delta" else { return nil }
            servedDelta = true
            let body = DensityCodec.encodeDelta(indices: [3], values: [42])
            return .binary(
                body,
                status: 200,
                headers: [
                    "X-Dent-Delta-Count": "1",
                    "X-Dent-State-Version": "2",
                    "X-Dent-Epoch": "abc123",
                    "X-Dent-Life-Remaining": "999999998",
                ]
            )
        }
        await store.syncDensity()
        await store.syncDensity()
        XCTAssertTrue(servedDelta)
        XCTAssertEqual(store.density[3], 42)
        XCTAssertEqual(store.stateVersion, 2)
        XCTAssertEqual(store.lifeRemaining, 999_999_998)
        XCTAssertEqual(store.displayLifeSpent, 2)
    }

    func testStrikeSyncAsksDeltaFromLoadedDensityVersion() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            if request.url?.path == "/api/staging/strike_aim" {
                return self.strikeJSON(applied: true, life: 999_999_999, version: 1)
            }
            if request.url?.path == "/api/staging/density" {
                return self.densityResponse(version: 0)
            }
            if request.url?.path == "/api/staging/delta" {
                return .status(204, nil)
            }
            return nil
        }
        await store.syncDensity()
        XCTAssertEqual(store.stateVersion, 0)
        MockURLProtocol.resetTraffic()
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        let deltaQueries = zip(MockURLProtocol.sentPaths(), MockURLProtocol.sentQueries())
            .filter { $0.0 == "/api/staging/delta" }
            .map(\.1)
        XCTAssertFalse(deltaQueries.isEmpty)
        XCTAssertTrue(deltaQueries.allSatisfy { $0.contains("since=0") })
    }

    func testDelta410FetchesFullDensity() async {
        var densityCalls = 0
        MockURLProtocol.requestHandler = rockHandler { request in
            if request.url?.path == "/api/staging/density" {
                densityCalls += 1
                return self.densityResponse(version: densityCalls == 1 ? 1 : 9, epoch: densityCalls == 1 ? "abc123" : "fff111")
            }
            if request.url?.path == "/api/staging/delta" {
                return .status(410, ["resync": true])
            }
            return nil
        }
        await store.syncDensity()
        XCTAssertEqual(store.stateVersion, 1)
        await store.syncDensity()
        XCTAssertEqual(densityCalls, 2)
        XCTAssertEqual(store.stateVersion, 9)
        XCTAssertEqual(store.densityEpoch, "fff111")
    }

    func testDelta429DoesNotDownloadFullVolume() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/delta" ? .status(429, ["detail": "slow"]) : nil
        }
        await store.syncDensity()
        let densityCalls = MockURLProtocol.sentPaths().filter { $0 == "/api/staging/density" }.count
        XCTAssertEqual(densityCalls, 1)
        await store.syncDensity()
        XCTAssertEqual(MockURLProtocol.sentPaths().filter { $0 == "/api/staging/density" }.count, 1)
        XCTAssertTrue(store.reachable)
    }

    func testDelta5xxDoesNotDownloadFullVolume() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/delta" ? .status(503, ["detail": "waking"]) : nil
        }
        await store.syncDensity()
        await store.syncDensity()
        XCTAssertEqual(MockURLProtocol.sentPaths().filter { $0 == "/api/staging/density" }.count, 1)
        XCTAssertFalse(store.reachable)
    }

    func testSerializedDeltaSyncNeverOverlaps() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.syncDensity()
        MockURLProtocol.resetTraffic()
        MockURLProtocol.holdRequests = true
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/delta" ? .status(204, nil) : nil
        }
        async let first: Void = store.syncDensity()
        await waitUntil { MockURLProtocol.inFlightCount >= 1 }
        async let second: Void = store.syncDensity()
        try? await Task.sleep(for: .milliseconds(80))
        XCTAssertEqual(MockURLProtocol.maxInFlight, 1)
        MockURLProtocol.holdRequests = false
        MockURLProtocol.releaseHolds()
        await first
        await second
        XCTAssertEqual(MockURLProtocol.maxInFlight, 1)
        XCTAssertGreaterThanOrEqual(MockURLProtocol.sentPaths().filter { $0 == "/api/staging/delta" }.count, 2)
    }

    func testCompletedStoneStopsNewStrikes() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(410, ["detail": "gone"]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertTrue(store.stoneComplete)
        XCTAssertEqual(queue.count, 0)
        store.enqueueStrike(sampleAim(u: 0.4, v: 0.4, w: 0.4))
        XCTAssertEqual(queue.count, 0)
        XCTAssertEqual(strikeBodies().filter { RockJSON.double($0["u"]) == 0.4 }.count, 0)
    }

    func testSetToolAcceptsOnlyPermittedLadder() {
        store.setTool(100)
        XCTAssertEqual(store.selectedToolK, 100)
        store.setTool(1000)
        XCTAssertEqual(store.selectedToolK, 1000)
        store.setTool(7)
        XCTAssertEqual(store.selectedToolK, 1000)
        store.setTool(1)
        XCTAssertEqual(store.selectedToolK, 1)
    }

    func testQueueCapacityRejectsNewStrikeWithoutDiscarding() {
        for i in 0..<PendingStrikeStore.capacity {
            XCTAssertTrue(queue.append(PendingStrike(aim: sampleAim(u: Double(i) / Double(PendingStrikeStore.capacity)))))
        }
        let firstID = queue.strikes().first?.id
        store.enqueueStrike(sampleAim(u: 0.123))
        XCTAssertTrue(store.queueIsFull)
        XCTAssertEqual(queue.count, PendingStrikeStore.capacity)
        XCTAssertEqual(queue.strikes().first?.id, firstID)
        XCTAssertFalse(queue.strikes().contains { $0.aim.u == 0.123 })
    }

    func testServer500RetainsAndRetriesSameUUID() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(500, ["detail": "boom"]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 1)
        XCTAssertEqual(store.lifeRemaining, 1_000_000_000)
        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        let ids = strikeUUIDs()
        XCTAssertGreaterThanOrEqual(ids.count, 2)
        XCTAssertEqual(Set(ids).count, 1)
    }

    func testMalformedSuccessRetainsStrikeForRetry() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .json(["unexpected": true]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 1)
        XCTAssertEqual(store.lifeRemaining, 1_000_000_000)
        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(Set(strikeUUIDs()).count, 1)
    }

    func testStopBackgroundWorkCancelsScheduledRetry() async {
        store.retryDelayStart = 0.1
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(429, ["detail": "Slow down."]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertEqual(strikeUUIDs().count, 1)
        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        try? await Task.sleep(for: .milliseconds(400))
        XCTAssertEqual(strikeUUIDs().count, 1)
        XCTAssertEqual(store.pendingCount, 1)
    }

    func testScheduledRetryFiresAfterCooldown() async {
        store.retryDelayStart = 0.1
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(429, ["detail": "Slow down."]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        XCTAssertTrue(store.coolingDown)
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await waitUntil { self.store.pendingCount == 0 }
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(store.lifeRemaining, 999_999_999)
        XCTAssertEqual(Set(strikeUUIDs()).count, 1)
    }

    func testGenesisFallbackWhenLiveDensityUnavailable() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/density" ? .status(503, ["detail": "waking"]) : nil
        }
        await store.syncDensity()
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/dent_density_f32.bin"))
    }

    func testVolumeMetaLoadsPhysicalRockFrame() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.refresh()
        XCTAssertEqual(store.volumeMeta?.gridL, 72)
        XCTAssertEqual(store.volumeMeta?.isoLevel ?? 0, 120, accuracy: 0.0001)
        XCTAssertEqual(store.volumeMeta?.origin.first ?? 0, -1.0500030517578125, accuracy: 1e-9)
    }
}

final class PendingStrikeStoreTests: XCTestCase {
    private var defaults: UserDefaults!

    override func setUp() {
        defaults = UserDefaults(suiteName: "test.dent.store")!
        defaults.removePersistentDomain(forName: "test.dent.store")
    }

    private func aim() -> StrikeAim {
        StrikeAim(u: 0.1, v: 0.2, w: 0.3, toolK: 1, originWorld: [1, 2, 3], dirWorld: [0, -1, 0])
    }

    func testPersistAcrossInstancesKeepsUUIDAndAim() {
        let first = PendingStrikeStore(defaults: defaults)
        let pending = PendingStrike(aim: aim())
        first.append(pending)
        let second = PendingStrikeStore(defaults: defaults)
        XCTAssertEqual(second.count, 1)
        XCTAssertEqual(second.strikes().first?.id, pending.id)
        XCTAssertEqual(second.strikes().first?.aim, pending.aim)
    }

    func testRemoveByIds() {
        let store = PendingStrikeStore(defaults: defaults)
        let a = PendingStrike(aim: aim())
        var later = aim()
        later.u = 0.9
        let b = PendingStrike(aim: later)
        store.append(a)
        store.append(b)
        store.removeAll(ids: [a.id])
        XCTAssertEqual(store.strikes().map(\.id), [b.id])
    }

    func testAppendAtCapacityRejectsAndPreserves() {
        let store = PendingStrikeStore(defaults: defaults)
        let first = PendingStrike(aim: aim())
        var lastAim = aim()
        lastAim.u = 1
        let last = PendingStrike(aim: lastAim)
        XCTAssertTrue(store.append(first))
        for _ in 1..<(PendingStrikeStore.capacity - 1) {
            store.append(PendingStrike(aim: aim()))
        }
        XCTAssertTrue(store.append(last))
        var overflowAim = aim()
        overflowAim.u = 0.9
        let overflow = PendingStrike(aim: overflowAim)
        XCTAssertFalse(store.append(overflow))
        XCTAssertEqual(store.count, PendingStrikeStore.capacity)
        XCTAssertEqual(store.strikes().first?.id, first.id)
        XCTAssertEqual(store.strikes().last?.id, last.id)
        XCTAssertFalse(store.strikes().contains(overflow))
    }

    func testRejectionTallyPersists() {
        let store = PendingStrikeStore(defaults: defaults)
        XCTAssertEqual(store.rejectedCount, 0)
        store.recordRejection()
        store.recordRejection()
        let reopened = PendingStrikeStore(defaults: defaults)
        XCTAssertEqual(reopened.rejectedCount, 2)
    }
}

final class RockCodecTests: XCTestCase {
    func testDensityRoundTripLittleEndian() {
        var values = [Float](repeating: 0, count: RockGrid.densityCount)
        values[0] = 120
        values[10] = 3.5
        let data = DensityCodec.encodeFloats(values)
        XCTAssertEqual(data.count, 1_492_992)
        let decoded = DensityCodec.floats(from: data)
        XCTAssertEqual(decoded?[0], 120)
        XCTAssertEqual(decoded?[10], 3.5)
    }

    func testDeltaLayoutIsIndicesThenValues() {
        let data = DensityCodec.encodeDelta(indices: [1, 4], values: [9, 8])
        XCTAssertEqual(data.count, 16)
        let decoded = DensityCodec.delta(from: data, count: 2)
        XCTAssertEqual(decoded?.indices, [1, 4])
        XCTAssertEqual(decoded?.values, [9, 8])
    }

    func testColorVolumeByteLength() {
        XCTAssertEqual(RockGrid.colorBytes, 28_311_552)
        XCTAssertEqual(RockGrid.densityBytes, 1_492_992)
    }
}

final class ModelTests: XCTestCase {
    func testDentCodableRoundTrip() throws {
        let dent = Dent(position: CGPoint(x: 0.25, y: 0.75), mac: "abc-1234", at: Date(timeIntervalSince1970: 1_234))
        let data = try JSONEncoder().encode(dent)
        let decoded = try JSONDecoder().decode(Dent.self, from: data)
        XCTAssertEqual(decoded.position.x, dent.position.x, accuracy: 0.0001)
        XCTAssertEqual(decoded.position.y, dent.position.y, accuracy: 0.0001)
        XCTAssertEqual(decoded.mac, dent.mac)
        XCTAssertEqual(decoded.at.timeIntervalSince1970, 1_234, accuracy: 0.001)
    }

    func testGlobalRoundTrip() {
        for (u, v) in [(0.13, 0.77), (0.0, 0.5), (0.999, 0.02), (0.5, 1.0), (0.25, 0.999)] {
            let point = Globe.spherePoint(u: u, v: v)
            let back = Globe.globe(from: point)
            XCTAssertEqual(back.u, u, accuracy: 1e-9, "u failed for (\(u), \(v))")
            XCTAssertEqual(back.v, v, accuracy: 1e-9, "v failed for (\(u), \(v))")
        }
    }

    func testRotateInvertsUnrotate() {
        let point = Globe.spherePoint(u: 0.31, v: 0.64)
        let rotated = Globe.rotate(point, yaw: 1.234, pitch: -0.432)
        let back = Globe.unrotate(rotated, yaw: 1.234, pitch: -0.432)
        XCTAssertLessThan(simd_length(point - back), 1e-9)
        XCTAssertEqual(simd_length(rotated), 1, accuracy: 1e-12)
    }

    func testGlobeRejectsOffSphereInput() {
        let scaled = Globe.spherePoint(u: 0.4, v: 0.6) * 17.0
        let coordinates = Globe.globe(from: scaled)
        let standard = Globe.spherePoint(u: 0.4, v: 0.6)
        XCTAssertEqual(coordinates.u, Globe.globe(from: standard).u, accuracy: 1e-12)
        XCTAssertEqual(coordinates.v, Globe.globe(from: standard).v, accuracy: 1e-12)
    }
}

final class MockURLProtocol: URLProtocol {
    static var requestHandler: ((URLRequest) -> MockResponse?)?
    private static let sentLock = NSLock()
    private static var sentRequests: [(path: String, query: String, body: Data)] = []
    static var inFlightCount = 0
    static var maxInFlight = 0

    enum MockResponse {
        case json([String: Any])
        case status(Int, [String: Any]?)
        case binary(Data, status: Int, headers: [String: String])
    }

    static let holdGate = DispatchSemaphore(value: 0)
    static var holdRequests = false

    static func reset() {
        sentLock.lock()
        defer { sentLock.unlock() }
        requestHandler = nil
        sentRequests = []
        holdRequests = false
        inFlightCount = 0
        maxInFlight = 0
        while holdGate.wait(timeout: .now()) == .success {}
    }

    static func resetTraffic() {
        sentLock.lock()
        defer { sentLock.unlock() }
        sentRequests = []
        inFlightCount = 0
        maxInFlight = 0
    }

    static func releaseHolds() {
        for _ in 0..<32 {
            holdGate.signal()
        }
    }

    static func sentBodies(path: String) -> [Data] {
        sentLock.lock()
        defer { sentLock.unlock() }
        return sentRequests.filter { $0.path == path }.map(\.body)
    }

    static func sentPaths() -> [String] {
        sentLock.lock()
        defer { sentLock.unlock() }
        return sentRequests.map(\.path)
    }

    static func sentQueries() -> [String] {
        sentLock.lock()
        defer { sentLock.unlock() }
        return sentRequests.map(\.query)
    }

    static func bodyDictionary(_ data: Data) -> [String: Any]? {
        try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body = Self.bodyData(from: request) ?? Data()
        Self.sentLock.lock()
        Self.sentRequests.append((request.url?.path ?? "", request.url?.query ?? "", body))
        Self.inFlightCount += 1
        Self.maxInFlight = max(Self.maxInFlight, Self.inFlightCount)
        Self.sentLock.unlock()
        defer {
            Self.sentLock.lock()
            Self.inFlightCount -= 1
            Self.sentLock.unlock()
        }
        guard let handler = Self.requestHandler, request.url != nil else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        if Self.holdRequests {
            _ = Self.holdGate.wait(timeout: .now() + 10)
        }
        switch handler(request) {
        case .some(.json(let payload)):
            respond(200, payload: payload, data: nil, headers: ["Content-Type": "application/json"])
        case .some(.status(let code, let payload)):
            respond(code, payload: payload ?? [:], data: nil, headers: ["Content-Type": "application/json"])
        case .some(.binary(let data, let status, let headers)):
            respond(status, payload: nil, data: data, headers: headers)
        case .none:
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
        }
    }

    override func stopLoading() {}

    private func respond(_ code: Int, payload: [String: Any]?, data: Data?, headers: [String: String]) {
        let body: Data
        if let data {
            body = data
        } else if code == 204 {
            body = Data()
        } else {
            body = (try? JSONSerialization.data(withJSONObject: payload ?? [:])) ?? Data()
        }
        let response = HTTPURLResponse(
            url: request.url!,
            statusCode: code,
            httpVersion: nil,
            headerFields: headers
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }

    private static func bodyData(from request: URLRequest) -> Data? {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        let bufferSize = 4096
        let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity: bufferSize)
        defer { buffer.deallocate() }
        while stream.hasBytesAvailable {
            let read = stream.read(buffer, maxLength: bufferSize)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
        return data
    }
}
