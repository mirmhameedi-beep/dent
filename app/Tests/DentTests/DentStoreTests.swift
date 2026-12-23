import CryptoKit
import MetalKit
import SwiftUI
import XCTest
@testable import Dent

/// XCTest may overlap async methods; these tests share MockURLProtocol.
actor DentStoreTestSerial {
    static let shared = DentStoreTestSerial()
    private var busy = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func acquire() async {
        if !busy {
            busy = true
            return
        }
        await withCheckedContinuation { waiters.append($0) }
    }

    func release() {
        if waiters.isEmpty {
            busy = false
        } else {
            waiters.removeFirst().resume()
        }
    }
}

@MainActor
final class DentStoreTests: XCTestCase {
    private var store: DentStore!
    private var queue: PendingStrikeStore!
    private var defaults: UserDefaults!
    private var defaultsName = ""

    override func setUp() async throws {
        await DentStoreTestSerial.shared.acquire()
        MockURLProtocol.reset()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        config.timeoutIntervalForRequest = RockTimeout.request
        config.timeoutIntervalForResource = RockTimeout.resource
        defaultsName = "test.dent.pending.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: defaultsName)!
        defaults.removePersistentDomain(forName: defaultsName)
        queue = PendingStrikeStore(defaults: defaults)
        store = await DentStore(
            baseURL: MockURLProtocol.baseURL,
            session: URLSession(configuration: config),
            pendingStore: queue
        )
    }

    override func tearDown() async throws {
        MockURLProtocol.holdRequests = false
        MockURLProtocol.releaseHolds()
        store?.stopBackgroundWork()
        if !defaultsName.isEmpty {
            defaults?.removePersistentDomain(forName: defaultsName)
        }
        await DentStoreTestSerial.shared.release()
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

    private func previewMeta(
        life: Int64 = 1_000_000_000,
        version: Int = 0,
        strikes: Bool = true,
        colorHash: String? = "c0ffee",
        normalHash: String? = "n0rma1",
        detailHash: String? = "d00d"
    ) -> MockURLProtocol.MockResponse {
        var assets: [String: Any] = [:]
        assets["color"] = colorHash
        assets["normal"] = normalHash
        assets["detail"] = detailHash
        return .json([
            "ok": true,
            "strikes_enabled": strikes,
            "L0_lifetime": 1_000_000_000,
            "life_remaining": life,
            "staging_state_version": version,
            "poll_ms": 4000,
            "assets": assets,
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

    private func wallJSON(
        contributorCount: Int = 1,
        unattributed: Int = 0,
        entries: [[String: Any]]? = nil
    ) -> MockURLProtocol.MockResponse {
        let rows = entries ?? [[
            "public_id": "a1b2c3d4",
            "strike_count": 3,
            "dent_count": 3,
            "last_contribution_at": "2026-12-21T08:00:00Z",
        ]]
        return .json([
            "ok": true,
            "limit": 50,
            "contributor_count": contributorCount,
            "unattributed_strikes": unattributed,
            "entries": rows,
        ])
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
            case "/api/staging/wall":
                return self.wallJSON()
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
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": RockGrid.normalBytes])
            case "/mesh/dent_normal_rgba8.bin":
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

    private func waitUntil(_ condition: @MainActor () -> Bool, timeout: TimeInterval = 15) async {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if condition() { return }
            try? await Task.sleep(for: .milliseconds(20))
        }
        if condition() { return }
        XCTFail("timed out waiting for condition")
    }

    private func strikeBodies() -> [[String: Any]] {
        MockURLProtocol.sentBodies(path: "/api/staging/strike_aim").compactMap { MockURLProtocol.bodyDictionary($0) }
    }

    private func strikeUUIDs() -> [String] {
        strikeBodies().compactMap { $0["client_strike_uuid"] as? String }
    }

    private func sentQueries(for path: String) -> [String] {
        zip(MockURLProtocol.sentPaths(), MockURLProtocol.sentQueries())
            .filter { $0.0 == path }
            .map(\.1)
    }

    private func displayVolumeBytes(_ count: Int, fill: UInt8) -> Data {
        Data(repeating: fill, count: count)
    }

    private func sha12(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined().prefix(12).description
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
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/wall"))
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

    func testRefreshRequestsPhysicalWallNotLegacyWall() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/wall"
                ? self.wallJSON(contributorCount: 2, unattributed: 4)
                : nil
        }
        await store.refresh()
        XCTAssertFalse(MockURLProtocol.sentPaths().contains("/wall"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/wall"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/preview-meta"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/stone"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/api/staging/marks"))
        XCTAssertEqual(store.wall?.contributorCount, 2)
        XCTAssertEqual(store.wall?.unattributedStrikes, 4)
        XCTAssertEqual(store.wall?.entries.first?.publicId, "a1b2c3d4")
        XCTAssertEqual(store.wall?.entries.first?.dentCount, 3)
        XCTAssertNil(store.wallError)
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

    func testStrikeWithoutWorldRayIsRejectedLocally() async {
        MockURLProtocol.requestHandler = rockHandler()
        store.enqueueStrike(
            StrikeAim(u: 0.5, v: 0.5, w: 0.5, toolK: 1, originWorld: [], dirWorld: [])
        )
        XCTAssertEqual(store.pendingCount, 0)
        XCTAssertEqual(queue.strikes().count, 0)
        XCTAssertFalse(MockURLProtocol.sentPaths().contains("/api/staging/strike_aim"))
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
        XCTAssertEqual(body["contributor_id"] as? String, persisted?.contributorId)
        XCTAssertEqual(body["contributor_id"] as? String, store.mac.lowercased())
        XCTAssertEqual(RockJSON.doubles(body["origin_world"]), [0.0, 2.4, 0.0])
        XCTAssertEqual(RockJSON.doubles(body["dir_world"]), [0.0, -1.0, 0.0])
        XCTAssertNotNil(UUID(uuidString: body["client_strike_uuid"] as? String ?? ""))
        XCTAssertNotNil(UUID(uuidString: body["contributor_id"] as? String ?? ""))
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
        XCTAssertEqual(queue.strikes().first?.contributorId, original?.contributorId)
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
        let restartName = "test.dent.restart.\(UUID().uuidString)"
        let restartDefaults = UserDefaults(suiteName: restartName)!
        restartDefaults.removePersistentDomain(forName: restartName)
        let restartQueue = PendingStrikeStore(defaults: restartDefaults)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let firstStore = await DentStore(
            baseURL: MockURLProtocol.baseURL,
            session: URLSession(configuration: config),
            pendingStore: restartQueue
        )
        MockURLProtocol.requestHandler = { _ in nil }
        firstStore.enqueueStrike(sampleAim())
        await firstStore.flushPending()
        let originalID = restartQueue.strikes().first?.id
        let originalContributor = restartQueue.strikes().first?.contributorId
        XCTAssertNotNil(originalID)
        XCTAssertEqual(originalContributor, firstStore.mac.lowercased())
        firstStore.stopBackgroundWork()

        let restartedStore = await DentStore(
            baseURL: MockURLProtocol.baseURL,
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
        XCTAssertEqual(strikeBodies().first?["contributor_id"] as? String, originalContributor)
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
        await waitUntil { MockURLProtocol.currentInFlight >= 1 }
        async let second: Void = store.syncDensity()
        await waitUntil { MockURLProtocol.sentPaths().filter { $0 == "/api/staging/delta" }.count >= 1 }
        try? await Task.sleep(for: .milliseconds(80))
        XCTAssertEqual(MockURLProtocol.peakInFlight, 1)
        XCTAssertEqual(MockURLProtocol.currentInFlight, 1)
        MockURLProtocol.holdRequests = false
        MockURLProtocol.releaseHolds()
        await first
        await second
        XCTAssertEqual(MockURLProtocol.peakInFlight, 1)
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
        store.enqueueStrike(sampleAim(u: 0.123456))
        XCTAssertTrue(store.queueIsFull)
        XCTAssertEqual(queue.count, PendingStrikeStore.capacity)
        XCTAssertEqual(queue.strikes().first?.id, firstID)
        XCTAssertFalse(queue.strikes().contains { $0.aim.u == 0.123456 })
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
        store.retryDelayStart = 5.0
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim" ? .status(429, ["detail": "Slow down."]) : nil
        }
        queue.append(PendingStrike(aim: sampleAim()))
        await store.flushPending()
        await waitUntil { self.strikeUUIDs().count == 1 }
        XCTAssertEqual(strikeUUIDs().count, 1)
        store.stopBackgroundWork()
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        try? await Task.sleep(for: .milliseconds(5500))
        XCTAssertEqual(strikeUUIDs().count, 1)
        XCTAssertEqual(store.pendingCount, 1)
    }

    func testSendLeftByAnEarlierTestIsNotCounted() async {
        queue.append(PendingStrike(aim: sampleAim()))
        MockURLProtocol.reset() // the next test starts while this store still has a strike to send
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(strikeUUIDs().count, 0)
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
        XCTAssertFalse(store.densityReady)
        XCTAssertNil(store.densityEpoch)
    }

    func testLiveDensityReadyAfterGenesisFallback() async {
        var liveAvailable = false
        MockURLProtocol.requestHandler = rockHandler { request in
            if request.url?.path == "/api/staging/density" {
                return liveAvailable ? self.densityResponse(version: 3, epoch: "live99") : .status(503, ["detail": "waking"])
            }
            return nil
        }
        await store.syncDensity()
        XCTAssertFalse(store.densityReady)
        liveAvailable = true
        await store.syncDensity()
        XCTAssertTrue(store.densityReady)
        XCTAssertEqual(store.densityEpoch, "live99")
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
    }

    func testQueuedStrikeResendsPersistedContributorAfterRelaunch() async {
        let frozenContributor = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        let pending = PendingStrike(aim: sampleAim(), contributorId: frozenContributor)
        queue.append(pending)
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/staging/strike_aim"
                ? self.strikeJSON(applied: true, life: 999_999_999, version: 1)
                : nil
        }
        await store.flushPending()
        XCTAssertEqual(strikeBodies().first?["contributor_id"] as? String, frozenContributor)
        XCTAssertEqual(strikeUUIDs().first, pending.id.uuidString.lowercased())
    }

    func testVolumeMetaLoadsPhysicalRockFrame() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.refresh()
        XCTAssertEqual(store.volumeMeta?.gridL, 72)
        XCTAssertEqual(store.volumeMeta?.isoLevel ?? 0, 120, accuracy: 0.0001)
        XCTAssertEqual(store.volumeMeta?.origin.first ?? 0, -1.0500030517578125, accuracy: 1e-9)
    }

    func testPreviewMetaParsesNormalAssetHash() async {
        MockURLProtocol.requestHandler = rockHandler()
        await store.refresh()
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/dent_color_rgba8.bin"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/normal_meta.json"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/dent_normal_rgba8.bin"))
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/detail.png"))
        XCTAssertEqual(sentQueries(for: "/mesh/dent_color_rgba8.bin"), ["v=c0ffee"])
        XCTAssertEqual(sentQueries(for: "/mesh/dent_normal_rgba8.bin"), ["v=n0rma1"])
        XCTAssertEqual(sentQueries(for: "/mesh/detail.png"), ["v=d00d"])
    }

    func testColourAndNormalVolumesLoadWhenLengthMatchesMeta() async {
        let colour = displayVolumeBytes(64, fill: 0xA1)
        let normals = displayVolumeBytes(64, fill: 0xB2)
        let normalHash = sha12(normals)
        let detail = Data([0x89, 0x50, 0x4E, 0x47])
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return self.previewMeta(colorHash: self.sha12(colour), normalHash: normalHash, detailHash: self.sha12(detail))
            case "/mesh/color_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_color_rgba8.bin":
                return .binary(colour, status: 200, headers: [:])
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_normal_rgba8.bin":
                return .binary(normals, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertEqual(store.colorVolume, colour)
        XCTAssertEqual(store.normalVolume, normals)
        XCTAssertEqual(sentQueries(for: "/mesh/dent_normal_rgba8.bin"), ["v=\(normalHash)"])
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(store.densityReady)
        XCTAssertEqual(store.detailPNG, detail)
    }

    // MARK: - Bundled volumes and launch downloads

    private static let volumePaths = ["/mesh/dent_color_rgba8.bin", "/mesh/dent_normal_rgba8.bin", "/mesh/detail.png"]

    private func displayRequests() -> [String] {
        MockURLProtocol.sentPaths().filter { Self.volumePaths.contains($0) }
    }

    private func makeStore(_ loader: RockBundledLoader) -> DentStore {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        return DentStore(
            baseURL: MockURLProtocol.baseURL,
            session: URLSession(configuration: config),
            pendingStore: queue,
            bundledLoader: loader
        )
    }

    /// The hashes the live host published on 2026-12-23.
    private func liveMeta() -> MockURLProtocol.MockResponse {
        previewMeta(colorHash: "0dc9628c44eb", normalHash: "7467f23294cd", detailHash: "b0090f25cc06")
    }

    func testBundledVolumesAreTheAcceptedFiles() async {
        let bundled = await RockBundledLoader.shared.load()
        XCTAssertEqual(bundled.color?.sha256, "0dc9628c44eb286c9daf9312856aa7e6d39773411e865302e1892d8ac496f279")
        XCTAssertEqual(bundled.normal?.sha256, "7467f23294cdd08b7f9e3919ee53de435c608474ee173f282adbcd3fcdd57125")
        XCTAssertEqual(bundled.detail?.sha256, "b0090f25cc06ef1b8176786cb3f2c5c2102728b76c17c4ad8167204c3ceb0566")
        XCTAssertEqual(bundled.color?.data.count, 28_311_552)
        XCTAssertEqual(bundled.normal?.data.count, 28_311_552)
        XCTAssertEqual(bundled.detail?.data.count, 844_573)
        XCTAssertEqual(bundled.density.count, RockGrid.densityCount)
    }

    func testMatchingBundledVolumesAreNotDownloaded() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/preview-meta" ? self.liveMeta() : nil
        }
        await store.refresh()
        await store.pollSharedRock()
        await store.refresh()
        XCTAssertEqual(displayRequests(), [])
        XCTAssertNil(store.colorVolume)
        XCTAssertEqual(RockGenesisAssets.displayColor(store), store.bundled?.color)
        XCTAssertEqual(RockGenesisAssets.displayNormal(store), store.bundled?.normal)
        XCTAssertNotNil(RockGenesisAssets.displayDetail(store))
        let mesh = MockURLProtocol.servedBytes(prefix: "/mesh/")
        let density = MockURLProtocol.servedBytes(prefix: "/api/staging/density")
        RenderReport.append("launch-download displayVolumeBytes=0 meshMetadataBytes=\(mesh) densityBytes=\(density) (two refreshes and one poll; before: 57467677 display bytes per refresh)")
        XCTAssertLessThan(mesh, 1024)
    }

    func testMissingHashKeepsBundledVolumesWithoutDownloading() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/preview-meta" ? self.previewMeta(colorHash: nil, normalHash: nil, detailHash: nil) : nil
        }
        await store.refresh()
        XCTAssertEqual(displayRequests(), [])
        XCTAssertNotNil(RockGenesisAssets.displayColor(store))
        XCTAssertNotNil(RockGenesisAssets.displayNormal(store))
    }

    func testChangedColourDownloadsOnceAndRevertsToBundled() async {
        let colour = displayVolumeBytes(RockGrid.colorBytes, fill: 0x5A)
        let colourHash = sha12(colour)
        var reverted = false
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return reverted
                    ? self.liveMeta()
                    : self.previewMeta(colorHash: colourHash, normalHash: "7467f23294cd", detailHash: "b0090f25cc06")
            case "/mesh/dent_color_rgba8.bin":
                return .binary(colour, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertEqual(RockGenesisAssets.displayColor(store)?.data, colour)
        await store.refresh()
        await store.pollSharedRock()
        XCTAssertEqual(displayRequests(), ["/mesh/dent_color_rgba8.bin"])
        reverted = true
        await store.pollSharedRock()
        XCTAssertNil(store.colorVolume)
        XCTAssertEqual(RockGenesisAssets.displayColor(store), store.bundled?.color)
        XCTAssertEqual(displayRequests().count, 1)
    }

    func testColourHashMismatchKeepsBundledAndPollingDoesNotRepeatIt() async {
        let wrong = displayVolumeBytes(RockGrid.colorBytes, fill: 0x22)
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return self.previewMeta(colorHash: "0123456789ab", normalHash: "7467f23294cd", detailHash: "b0090f25cc06")
            case "/mesh/dent_color_rgba8.bin":
                return .binary(wrong, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertNil(store.colorVolume)
        XCTAssertEqual(RockGenesisAssets.displayColor(store), store.bundled?.color)
        await store.pollSharedRock()
        await store.pollSharedRock()
        XCTAssertEqual(displayRequests().count, 1)
        await store.refresh()
        XCTAssertEqual(displayRequests().count, 2)
    }

    /// `loadStone` moves `stateVersion` to the tip before the delta lands. The drawn density must
    /// still change when the delta does, or the screen and the picker disagree.
    func testDensityStampChangesWhenDeltaArrivesAfterStoneVersion() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/staging/stone":
                return self.stoneJSON(life: 999_999_998, version: 2)
            case "/api/staging/delta":
                return .binary(
                    DensityCodec.encodeDelta(indices: [3], values: [42]),
                    status: 200,
                    headers: ["X-Dent-Delta-Count": "1", "X-Dent-State-Version": "2", "X-Dent-Epoch": "abc123"]
                )
            default:
                return nil
            }
        }
        await store.syncDensity()
        store.stateVersion = 2
        let before = RockGenesisAssets.displayDensity(store).stamp
        await store.syncDensity()
        XCTAssertEqual(store.stateVersion, 2)
        XCTAssertEqual(store.density[3], 42)
        XCTAssertNotEqual(RockGenesisAssets.displayDensity(store).stamp, before)
    }

    func testHostedRockReadsBundledVolumesOnceOffTheMainThread() async throws {
        let loader = RockBundledLoader()
        let hosted = makeStore(loader)
        defer { hosted.stopBackgroundWork() }
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/api/preview-meta" ? self.liveMeta() : nil
        }
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 120, height: 120))
        window.windowScene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
        window.rootViewController = UIHostingController(rootView: Stone3DView().environmentObject(hosted))
        window.isHidden = false
        window.layoutIfNeeded()
        defer { window.isHidden = true }

        let view = try XCTUnwrap(Self.metalView(in: window), "Stone3DView did not create its MTKView")
        let renderer = try XCTUnwrap(view.delegate as? RockVolumeRenderer, "no renderer: is there a Metal device?")
        await hosted.refresh()
        await waitUntil { renderer.displayUploads == 3 }
        for version in 1...5 {
            hosted.stateVersion = Int64(version)
            try await Task.sleep(for: .milliseconds(50))
        }

        let stats = loader.stats
        RenderReport.append("bundled-reads viewUpdates=\(renderer.storeSyncs) reads=\(stats.reads) bytes=\(stats.bytes) mainThreadReads=\(stats.mainThreadReads) mainThreadBytes=\(stats.mainThreadBytes) (before: 3 reads and 57630502 bytes on the main thread per view update, 4 and 59123494 until a density arrived; that bundle held a 1007398-byte recompressed detail.png)")
        XCTAssertGreaterThan(renderer.storeSyncs, 1)
        XCTAssertEqual(stats.reads, 4)
        XCTAssertEqual(stats.bytes, 58_960_669)
        XCTAssertEqual(stats.mainThreadReads, 0)
        XCTAssertEqual(stats.mainThreadBytes, 0)
        XCTAssertEqual(renderer.displayUploads, 3)
    }

    private static func metalView(in view: UIView) -> MTKView? {
        if let metal = view as? MTKView { return metal }
        for child in view.subviews {
            if let found = metalView(in: child) { return found }
        }
        return nil
    }

    func testMissingNormalFailsSoftWithoutBlankingDensity() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            request.url?.path == "/mesh/dent_normal_rgba8.bin" ? .status(404, ["detail": "missing"]) : nil
        }
        await store.refresh()
        XCTAssertNil(store.normalVolume)
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(store.densityReady)
        XCTAssertEqual(store.densityEpoch, "abc123")
        XCTAssertTrue(store.reachable)
    }

    func testNormalLengthMismatchDoesNotApplyWrongVolume() async {
        let wrong = displayVolumeBytes(32, fill: 0xCC)
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_normal_rgba8.bin":
                return .binary(wrong, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertNil(store.normalVolume)
        XCTAssertNotEqual(store.normalVolume, wrong)
        XCTAssertEqual(sentQueries(for: "/mesh/dent_normal_rgba8.bin"), ["v=n0rma1"])
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(store.densityReady)
    }

    func testNormalHashMismatchDoesNotApplyWrongVolume() async {
        let good = displayVolumeBytes(64, fill: 0x11)
        let wrong = displayVolumeBytes(64, fill: 0x22)
        let goodHash = sha12(good)
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return self.previewMeta(normalHash: goodHash)
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_normal_rgba8.bin":
                return .binary(wrong, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertNil(store.normalVolume)
        XCTAssertNotEqual(store.normalVolume, wrong)
        XCTAssertEqual(sentQueries(for: "/mesh/dent_normal_rgba8.bin"), ["v=\(goodHash)"])
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(store.densityReady)

        MockURLProtocol.resetTraffic()
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return self.previewMeta(normalHash: goodHash)
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_normal_rgba8.bin":
                return .binary(good, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertEqual(store.normalVolume, good)

        MockURLProtocol.resetTraffic()
        MockURLProtocol.requestHandler = rockHandler { request in
            switch request.url?.path {
            case "/api/preview-meta":
                return self.previewMeta(normalHash: self.sha12(wrong))
            case "/mesh/normal_meta.json":
                return .json(["grid_l": 192, "byte_length": 64])
            case "/mesh/dent_normal_rgba8.bin":
                return .binary(good, status: 200, headers: [:])
            default:
                return nil
            }
        }
        await store.refresh()
        XCTAssertEqual(store.normalVolume, good)
        XCTAssertNotEqual(store.normalVolume, wrong)
        XCTAssertEqual(sentQueries(for: "/mesh/dent_normal_rgba8.bin"), ["v=\(sha12(wrong))"])
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertTrue(store.densityReady)
    }

    func testTapsStayBlockedUntilLiveDensityReadyWhenNormalMissing() async {
        MockURLProtocol.requestHandler = rockHandler { request in
            if request.url?.path == "/api/staging/density" {
                return .status(503, ["detail": "waking"])
            }
            if request.url?.path == "/mesh/dent_normal_rgba8.bin" {
                return .status(404, ["detail": "missing"])
            }
            return nil
        }
        await store.refresh()
        XCTAssertEqual(store.density.count, RockGrid.densityCount)
        XCTAssertFalse(store.densityReady)
        XCTAssertNil(store.densityEpoch)
        XCTAssertNil(store.normalVolume)
        XCTAssertTrue(MockURLProtocol.sentPaths().contains("/mesh/dent_density_f32.bin"))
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
        let pending = PendingStrike(aim: aim(), contributorId: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
        first.append(pending)
        let second = PendingStrikeStore(defaults: defaults)
        XCTAssertEqual(second.count, 1)
        XCTAssertEqual(second.strikes().first?.id, pending.id)
        XCTAssertEqual(second.strikes().first?.aim, pending.aim)
        XCTAssertEqual(second.strikes().first?.contributorId, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
    }

    func testLegacyQueuedStrikeBindsDeviceIDOnce() {
        struct LegacyPending: Codable {
            let id: UUID
            let aim: StrikeAim
        }
        let pending = LegacyPending(id: UUID(), aim: aim())
        let data = try! JSONEncoder().encode([pending])
        defaults.set(data, forKey: "dent.pendingStrikes")
        let store = PendingStrikeStore(defaults: defaults)
        let firstRead = store.strikes().first
        XCTAssertEqual(firstRead?.id, pending.id)
        XCTAssertNotNil(UUID(uuidString: firstRead?.contributorId ?? ""))
        XCTAssertEqual(firstRead?.contributorId, DeviceID.load().lowercased())
        let secondRead = PendingStrikeStore(defaults: defaults).strikes().first
        XCTAssertEqual(secondRead?.contributorId, firstRead?.contributorId)
        XCTAssertEqual(secondRead?.id, pending.id)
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
        XCTAssertEqual(RockGrid.normalBytes, 28_311_552)
        XCTAssertEqual(RockGrid.densityBytes, 1_492_992)
    }
}


final class MockURLProtocol: URLProtocol {
    private static let sentLock = NSLock()
    private static var storedHandler: ((URLRequest) -> MockResponse?)?
    private static var storedHoldRequests = false
    static var requestHandler: ((URLRequest) -> MockResponse?)? {
        get {
            sentLock.lock()
            defer { sentLock.unlock() }
            return storedHandler
        }
        set {
            sentLock.lock()
            defer { sentLock.unlock() }
            storedHandler = newValue
        }
    }
    private static var generation = 0
    /// New for every test. A send that an earlier test left behind can start after `reset()`; its old
    /// host gives it away, so it is refused and never counted against the test now running.
    static var baseURL: URL {
        sentLock.lock()
        defer { sentLock.unlock() }
        return URL(string: "https://test-\(generation).api.test")!
    }
    private static var sentRequests: [(path: String, query: String, body: Data)] = []
    private static var servedSizes: [(path: String, bytes: Int)] = []
    private static var inFlightCount = 0
    private static var maxInFlight = 0
    static var currentInFlight: Int {
        sentLock.lock()
        defer { sentLock.unlock() }
        return inFlightCount
    }
    static var peakInFlight: Int {
        sentLock.lock()
        defer { sentLock.unlock() }
        return maxInFlight
    }

    enum MockResponse {
        case json([String: Any])
        case status(Int, [String: Any]?)
        case binary(Data, status: Int, headers: [String: String])
    }

    static let holdGate = DispatchSemaphore(value: 0)
    static var holdRequests: Bool {
        get {
            sentLock.lock()
            defer { sentLock.unlock() }
            return storedHoldRequests
        }
        set {
            sentLock.lock()
            defer { sentLock.unlock() }
            storedHoldRequests = newValue
        }
    }

    static func reset() {
        holdRequests = false
        releaseHolds()
        let deadline = Date().addingTimeInterval(2)
        while currentInFlight > 0, Date() < deadline {
            Thread.sleep(forTimeInterval: 0.01)
        }
        sentLock.lock()
        defer { sentLock.unlock() }
        generation += 1
        storedHandler = nil
        sentRequests = []
        servedSizes = []
        storedHoldRequests = false
        inFlightCount = 0
        maxInFlight = 0
        while holdGate.wait(timeout: .now()) == .success {}
    }

    static func resetTraffic() {
        sentLock.lock()
        defer { sentLock.unlock() }
        sentRequests = []
        servedSizes = []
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

    static func servedBytes(prefix: String) -> Int {
        sentLock.lock()
        defer { sentLock.unlock() }
        return servedSizes.filter { $0.path.hasPrefix(prefix) }.map(\.bytes).reduce(0, +)
    }

    static func bodyDictionary(_ data: Data) -> [String: Any]? {
        try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard request.url?.host == Self.baseURL.host else {
            client?.urlProtocol(self, didFailWithError: URLError(.cancelled))
            return
        }
        let body = Self.bodyData(from: request) ?? Data()
        Self.sentLock.lock()
        Self.sentRequests.append((request.url?.path ?? "", request.url?.query ?? "", body))
        Self.inFlightCount += 1
        Self.maxInFlight = max(Self.maxInFlight, Self.inFlightCount)
        Self.sentLock.unlock()
        defer {
            Self.sentLock.lock()
            if Self.inFlightCount > 0 {
                Self.inFlightCount -= 1
            }
            Self.sentLock.unlock()
        }
        let handler = Self.requestHandler
        let hold = Self.holdRequests
        guard let handler, request.url != nil else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        if hold {
            _ = Self.holdGate.wait(timeout: .now() + 60)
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
        Self.sentLock.lock()
        Self.servedSizes.append((request.url?.path ?? "", body.count))
        Self.sentLock.unlock()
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
