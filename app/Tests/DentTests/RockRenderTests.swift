import Metal
import UIKit
import XCTest
import simd
@testable import Dent

/// Offscreen frames through the production Metal pipeline (`RockVolumeRenderer.encodeFrame`).
/// A missing Metal device or a failed command buffer fails these tests. Nothing here skips.
@MainActor
final class RockRenderTests: XCTestCase {
    private let meta = VolumeMeta.frozenGenesis
    private let voxel = VolumeMeta.frozenGenesis.span[0] / Double(VolumeMeta.frozenGenesis.gridL)

    /// The four scars on the live rock on 2026-12-23.
    private let liveMarks = [
        RockMark(x: 35.5, y: 8.561078575269207, z: 35.5, rd: 0.25205317541722405),
        RockMark(x: 43.30916396611106, y: 40.57619199860491, z: 60.10145612020984, rd: 0.25205317541722405),
        RockMark(x: 58.3828855012861, y: 18.132758345080145, z: 46.75415255838286, rd: 0.25205317541722405),
        RockMark(x: 39.25992908316742, y: 9.412254951825963, z: 36.83614287997907, rd: 0.6345433191197172),
    ]

    private enum RenderError: Error {
        case noMetalDevice
        case missingBundledVolume
        case setup(String)
        case commandBuffer(String)
    }

    override func setUp() async throws {
        continueAfterFailure = true
    }

    // MARK: - Density sampling

    func testDeviceChoosesExactDensityPath() throws {
        guard let device = MTLCreateSystemDefaultDevice() else { throw RenderError.noMetalDevice }
        let automatic = try XCTUnwrap(RockVolumeRenderer(meta: meta))
        let forced = try XCTUnwrap(RockVolumeRenderer(meta: meta, forceManualTrilinear: true))
        report("device name=\(device.name) supports32BitFloatFiltering=\(device.supports32BitFloatFiltering) automaticPath=\(automatic.densitySampling.rawValue)")
        XCTAssertEqual(
            automatic.densitySampling,
            device.supports32BitFloatFiltering ? .hardwareLinear : .manualTrilinear
        )
        XCTAssertEqual(forced.densitySampling, .manualTrilinear)
    }

    /// The real rock is empty at the box faces, so clamp-to-edge needs a volume that is not.
    func testDensityReadsMatchReferenceTrilinearIncludingEdges() throws {
        var random = SeededRandom(state: 0x0DE2_7000)
        let noisy = (0..<meta.densityCount).map { _ in Float.random(in: 0...240, using: &random) }
        var points: [SIMD3<Float>] = []
        for i in 0..<6000 {
            var t = SIMD3<Double>.random(in: 0.0001...0.9999, using: &random)
            if i % 2 == 0 {
                // Inside the half voxel next to a face, where one neighbour is past the edge.
                let near = Double.random(in: 0.0001...0.0065, using: &random)
                t[i / 2 % 3] = i % 4 == 0 ? near : 1 - near
            }
            points.append(SIMD3<Float>(RockVolumeMath.uvwToWorld(u: t.x, v: t.y, w: t.z, origin: meta.origin, span: meta.span)))
        }
        for renderer in try densityRenderers(noisy) {
            let sampled = try probe(renderer, rays: points.map { ($0, SIMD3<Float>(0, 0, 1)) })
            let worst = zip(points, sampled).map { point, out in
                abs(Double(out.z) - trilinear(SIMD3<Double>(point), noisy))
            }.max() ?? .infinity
            // Manual: 32-bit coordinate rounding, about 1e-5 voxel on a 240 step, three axes.
            // Hardware: filter weights carry 8 fractional bits, so one 1/256 step per axis.
            let tolerance = renderer.densitySampling == .manualTrilinear ? 0.05 : 3 * 240.0 / 256
            report("density-read path=\(renderer.densitySampling.rawValue) points=\(points.count) worstError=\(format(worst)) tolerance=\(format(tolerance)) (density units, range 0-240)")
            XCTAssertLessThanOrEqual(worst, tolerance)
        }
    }

    func testDrawnSurfaceAgreesWithPicker() async throws {
        let density = try await bundledAssets().density
        for renderer in try densityRenderers(density) {
            for shot in [Shot.hero, .close, .far] {
                renderer.camera = shot.camera(meta)
                let grid = 96
                let rays = pixelRays(renderer.camera, grid: grid)
                let drawn = try probe(renderer, rays: rays.map { (SIMD3<Float>($0.origin), SIMD3<Float>($0.direction)) })
                var both = 0, pickOnly = 0, drawOnly = 0, referenceMismatch = 0
                var pickGap: [Double] = [], referenceGap: [Double] = []
                for (ray, out) in zip(rays, drawn) {
                    let hit = out.x > 0.5
                    let picked = RockVolumePicker.pickIsoHit(rayOrigin: ray.origin, rayDirection: ray.direction, density: density, meta: meta)
                    switch (picked, hit) {
                    case (let pick?, true):
                        both += 1
                        let point = SIMD3(pick.point[0], pick.point[1], pick.point[2])
                        pickGap.append(abs(Double(out.y) - simd_length(point - ray.origin)) / voxel)
                    case (.some, false): pickOnly += 1
                    case (nil, true): drawOnly += 1
                    case (nil, false): break
                    }
                    let reference = referenceMarch(ray.origin, ray.direction, density)
                    if let reference, hit {
                        referenceGap.append(abs(Double(out.y) - reference) / voxel)
                    } else if (reference != nil) != hit {
                        referenceMismatch += 1
                    }
                }
                let iou = Double(both) / Double(max(both + pickOnly + drawOnly, 1))
                report("""
                surface path=\(renderer.densitySampling.rawValue) view=\(shot.name) rays=\(rays.count) both=\(both) \
                pickerOnly=\(pickOnly) drawnOnly=\(drawOnly) IoU=\(format(iou)) \
                pickerGapVoxels median=\(format(percentile(pickGap, 0.5))) p95=\(format(percentile(pickGap, 0.95))) max=\(format(percentile(pickGap, 1))) \
                referenceGapVoxels median=\(format(percentile(referenceGap, 0.5))) p99=\(format(percentile(referenceGap, 0.99))) max=\(format(percentile(referenceGap, 1))) referenceMismatchRays=\(referenceMismatch)
                """)
                // Same surface, but the screen marches in fixed steps and can step over a thin ridge
                // that the picker and the server hit. Those rays are rare and are reported.
                XCTAssertGreaterThanOrEqual(iou, 0.99)
                XCTAssertLessThanOrEqual(percentile(pickGap, 0.95), 0.25)
                // Against a double-precision trilinear march the shader itself must be right.
                XCTAssertLessThanOrEqual(percentile(referenceGap, 0.99), 0.02)
                XCTAssertLessThanOrEqual(Double(referenceMismatch), 0.002 * Double(rays.count))
            }
        }
    }

    /// The server decides where a dent goes, so the picker must agree with the server's own raycast.
    /// Server hits: web-preview/tools/make_pick_fixture.py. The shader is measured, not judged, here.
    func testPickerAgreesWithServerHits() async throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "server_pick_rays", withExtension: "bin"))
        let rows = try XCTUnwrap(DensityCodec.floats(from: Data(contentsOf: url), expectedCount: 18432 * 7))
        XCTAssertEqual(rows.count, 18432 * 7)
        let density = try await bundledAssets().density
        var rays: [(SIMD3<Float>, SIMD3<Float>)] = []
        var server: [Double?] = [], picked: [Double?] = []
        for i in Swift.stride(from: 0, to: rows.count, by: 7) {
            let origin = SIMD3<Float>(rows[i], rows[i + 1], rows[i + 2])
            let direction = SIMD3<Float>(rows[i + 3], rows[i + 4], rows[i + 5])
            rays.append((origin, direction))
            server.append(rows[i + 6] < 0 ? nil : Double(rows[i + 6]))
            let hit = RockVolumePicker.pickIsoHit(
                rayOrigin: SIMD3<Double>(origin), rayDirection: SIMD3<Double>(direction), density: density, meta: meta
            )
            picked.append(hit.map { simd_length(SIMD3($0.point[0], $0.point[1], $0.point[2]) - SIMD3<Double>(origin)) })
        }
        let serverGaps = zip(picked, server).compactMap { pick, hit -> Double? in
            guard let pick, let hit else { return nil }
            return abs(pick - hit) / voxel
        }
        let disagreements = zip(picked, server).filter { ($0 == nil) != ($1 == nil) }.count
        let worst = percentile(serverGaps, 1)
        report("picker-vs-server rays=\(rays.count) bothHit=\(serverGaps.count) hitOrMissDisagreements=\(disagreements) gapsOver1Voxel=\(serverGaps.filter { $0 > 1 }.count) medianGap=\(format(percentile(serverGaps, 0.5))) worstGap=\(format(worst))")
        for renderer in try densityRenderers(density) {
            let drawn = try probe(renderer, rays: rays).map { $0.x > 0.5 ? Double($0.y) : nil }
            let refused = zip(drawn, picked).filter { $0 != nil && $1 == nil }.count
            let undrawn = zip(drawn, picked).filter { $0 == nil && $1 != nil }.count
            let gaps = zip(drawn, picked).compactMap { screen, pick -> Double? in
                guard let screen, let pick else { return nil }
                return abs(screen - pick) / voxel
            }
            report("picker-vs-screen path=\(renderer.densitySampling.rawValue) drawn=\(drawn.compactMap { $0 }.count) visibleRockRefused=\(refused) hitsWhereNothingDrawn=\(undrawn) gapsOver1Voxel=\(gaps.filter { $0 > 1 }.count)")
        }
        XCTAssertGreaterThan(serverGaps.count, 5000)
        XCTAssertEqual(disagreements, 0)
        XCTAssertLessThan(worst, 0.02)
    }

    func testNativeAndManualFramesAgree() async throws {
        let native = try await makeRenderer(forceManual: false)
        guard native.densitySampling == .hardwareLinear else {
            report("BLOCKED native-vs-manual: this device cannot filter r32Float, so there is no native frame to compare. The manual path was still checked against the CPU reference.")
            return
        }
        let manual = try await makeRenderer(forceManual: true)
        for shot in [Shot.hero, .close, .far] {
            native.camera = shot.camera(meta)
            manual.camera = shot.camera(meta)
            let a = try render(native, size: 256)
            let b = try render(manual, size: 256)
            let deltas = (0..<a.count).map { a.delta(b, $0) }
            let mean = Double(deltas.reduce(0, +)) / Double(deltas.count)
            let large = Double(deltas.filter { $0 > 8 }.count) / Double(deltas.count)
            report("native-vs-manual view=\(shot.name) meanDelta=\(format(mean)) maxDelta=\(deltas.max() ?? 0) over8=\(format(large)) tolerance mean<=1 over8<=0.02 (8-bit levels)")
            // 8-bit filter weights move density by under one unit. That is invisible on the
            // surface, but AO is six in/out votes and a borderline vote can flip (about 8 levels).
            XCTAssertLessThanOrEqual(mean, 1)
            XCTAssertLessThanOrEqual(large, 0.02)
        }
    }

    // MARK: - Frames

    func testRockSilhouetteMatchesPicker() async throws {
        let assets = try await bundledAssets()
        let density = assets.density
        let color = try XCTUnwrap(assets.color)
        let white = DisplayAsset(data: Data(repeating: 255, count: color.data.count))
        let size = 256
        let stride = 2
        for renderer in try await frameRenderers() {
            for shot in [Shot.hero, .far] {
                renderer.camera = shot.camera(meta)
                let empty = try emptyFrame(renderer, density: density, size: size)
                // A dark crevice can match the background colour, so the mask comes from white stone.
                renderer.setColorVolume(white)
                let frame = try render(renderer, size: size)
                renderer.setColorVolume(color)
                let grid = size / stride
                var drawn = [Bool](), picked = [Bool]()
                for y in 0..<grid {
                    for x in 0..<grid {
                        let px = x * stride, py = y * stride
                        drawn.append(frame.delta(empty, py * size + px) > 4)
                        let ray = renderer.camera.ray(
                            viewSize: CGSize(width: size, height: size),
                            tap: CGPoint(x: Double(px) + 0.5, y: Double(py) + 0.5)
                        )
                        picked.append(RockVolumePicker.pickIsoHit(rayOrigin: ray.origin, rayDirection: ray.direction, density: density, meta: meta) != nil)
                    }
                }
                let union = zip(drawn, picked).filter { $0 || $1 }.count
                let shared = zip(drawn, picked).filter { $0 && $1 }.count
                let iou = Double(shared) / Double(max(union, 1))
                let farthest = farthestDisagreement(drawn, picked, grid: grid) * Double(stride)
                // One cell diagonal, projected at the front of the volume, plus the sampling stride.
                let frontDepth = Double(renderer.camera.radius) - meta.span[0] / 2
                let band = 3.0.squareRoot() * voxel * pixelsPerUnit(depth: frontDepth, size: size) + Double(stride)
                report("silhouette path=\(renderer.densitySampling.rawValue) view=\(shot.name) rockFraction=\(format(Double(shared) / Double(grid * grid))) IoU=\(format(iou)) farthestDisagreementPx=\(format(farthest)) allowedPx=\(format(band))")
                XCTAssertGreaterThan(shared, grid * grid / 10, "the rock is missing from the frame")
                XCTAssertGreaterThanOrEqual(iou, 0.96)
                XCTAssertLessThanOrEqual(farthest, band)
            }
        }
    }

    func testPBRChangesTheRockAndNothingElse() async throws {
        let assets = try await bundledAssets()
        let renderer = try await makeRenderer(forceManual: true)
        renderer.camera = Shot.hero.camera(meta)
        let on = try render(renderer, size: 256)
        let empty = try emptyFrame(renderer, density: assets.density, size: 256)
        renderer.setNormalVolume(nil)
        let off = try render(renderer, size: 256)
        let rock = (0..<on.count).filter { on.delta(empty, $0) > 4 }
        let outside = (0..<on.count).filter { on.delta(empty, $0) == 0 && off.delta(empty, $0) == 0 }
        let mean = Double(rock.map { on.delta(off, $0) }.reduce(0, +)) / Double(max(rock.count, 1))
        report("pbr-toggle rockPixels=\(rock.count) meanDelta=\(format(mean)) untouchedBackground=\(outside.count)")
        XCTAssertGreaterThan(mean, 4)
        XCTAssertGreaterThan(outside.count, 256 * 256 / 10)
    }

    func testMarksPaintOnlyTheirOwnPixels() async throws {
        let density = try await bundledAssets().density
        let renderer = try await makeRenderer(forceManual: true)
        renderer.camera = Shot.marked.camera(meta)
        let size = 512
        let clean = try render(renderer, size: size)
        renderer.setMarks(liveMarks)
        let marked = try render(renderer, size: size)

        var footprints: [(center: SIMD2<Double>, radius: Double)] = []
        for (index, mark) in liveMarks.enumerated() {
            let world = RockVolumeMath.uvwToWorld(
                u: (mark.x + 0.5) / Double(meta.gridL),
                v: (mark.y + 0.5) / Double(meta.gridL),
                w: (mark.z + 0.5) / Double(meta.gridL),
                origin: meta.origin,
                span: meta.span
            )
            let eye = SIMD3<Double>(renderer.camera.position)
            let hit = RockVolumePicker.pickIsoHit(rayOrigin: eye, rayDirection: world - eye, density: density, meta: meta)
            let gap = hit.map { simd_length(SIMD3($0.point[0], $0.point[1], $0.point[2]) - world) / voxel } ?? .infinity
            XCTAssertLessThan(gap, 2, "mark \(index) should be visible from the marked camera")

            let (center, depth) = project(world, renderer.camera, size: size)
            let radius = (mark.rd * 1.32 + 0.07) * voxel * pixelsPerUnit(depth: depth, size: size)
            footprints.append((center, radius))
            let peak = marked.peakDelta(clean, around: center, radius: 1.5)
            report("mark index=\(index) pixel=(\(format(center.x)),\(format(center.y))) radiusPx=\(format(radius)) peakDelta=\(peak)")
            XCTAssertGreaterThanOrEqual(peak, 12, "mark \(index) did not darken its own pixels")
        }

        var changed = 0, stray = 0
        for y in 0..<size {
            for x in 0..<size where marked.delta(clean, y * size + x) > 0 {
                changed += 1
                let pixel = SIMD2(Double(x) + 0.5, Double(y) + 0.5)
                if !footprints.contains(where: { simd_length(pixel - $0.center) <= $0.radius + 2 }) { stray += 1 }
            }
        }
        report("marks changedPixels=\(changed) outsideFootprints=\(stray)")
        XCTAssertGreaterThan(changed, 0)
        XCTAssertEqual(stray, 0)
    }

    func testSameSizeReplacementReachesTheScreen() async throws {
        let assets = try await bundledAssets()
        let renderer = try await makeRenderer(forceManual: true)
        renderer.camera = Shot.hero.camera(meta)
        let original = try render(renderer, size: 256)
        let uploads = renderer.displayUploads

        renderer.setColorVolume(assets.color)
        renderer.setNormalVolume(assets.normal)
        XCTAssertEqual(renderer.displayUploads, uploads, "unchanged bytes must not upload again")

        let color = try XCTUnwrap(assets.color)
        renderer.setColorVolume(DisplayAsset(data: Data(repeating: 200, count: color.data.count)))
        let recolored = try render(renderer, size: 256)
        renderer.setColorVolume(color)
        let restored = try render(renderer, size: 256)

        let normal = try XCTUnwrap(assets.normal)
        // World +X everywhere, mid roughness.
        var flat = Data(repeating: 128, count: normal.data.count)
        flat.withUnsafeMutableBytes { raw in
            for i in Swift.stride(from: 0, to: raw.count, by: 4) { raw[i] = 255 }
        }
        renderer.setNormalVolume(DisplayAsset(data: flat))
        let relit = try render(renderer, size: 256)

        // detail.png is only drawn while normals are missing.
        renderer.setNormalVolume(nil)
        var dark = try XCTUnwrap(solidPNG(white: 0.1))
        var light = try XCTUnwrap(solidPNG(white: 0.9))
        let length = max(dark.count, light.count)
        dark.append(Data(count: length - dark.count)) // bytes after IEND are ignored
        light.append(Data(count: length - light.count))
        renderer.setDetailPNG(DisplayAsset(data: dark))
        let darkDetail = try render(renderer, size: 256)
        renderer.setDetailPNG(DisplayAsset(data: light))
        let lightDetail = try render(renderer, size: 256)

        report("same-size-replacement meanDelta color=\(format(original.meanDelta(recolored))) normal=\(format(original.meanDelta(relit))) detail=\(format(darkDetail.meanDelta(lightDetail))) restoredColor=\(format(original.meanDelta(restored)))")
        XCTAssertGreaterThan(original.meanDelta(recolored), 5)
        XCTAssertGreaterThan(original.meanDelta(relit), 0.5)
        XCTAssertGreaterThan(darkDetail.meanDelta(lightDetail), 0.5)
        XCTAssertEqual(original.meanDelta(restored), 0)
    }

    // MARK: - Review frames

    /// Writes the PNGs a person compares with the website. Drawing them is not a look approval.
    func testWriteReviewFrames() async throws {
        let size = 768
        var cameras: [[String: Any]] = []
        for renderer in try await frameRenderers() {
            for shot in Shot.review {
                renderer.camera = shot.camera(meta)
                renderer.setMarks(shot.marked ? liveMarks : [])
                let frame = try render(renderer, size: size)
                try write(frame.png(), "ios_\(shot.name)_pbr_\(renderer.densitySampling.rawValue).png")
                if renderer.densitySampling == .manualTrilinear {
                    let camera = renderer.camera
                    cameras.append([
                        "name": shot.name,
                        "position": [camera.position.x, camera.position.y, camera.position.z].map(Double.init),
                        "target": [camera.target.x, camera.target.y, camera.target.z].map(Double.init),
                        "fov_y_degrees": Double(camera.fovYDegrees),
                        "width": size,
                        "height": size,
                        "marks": shot.marked ? liveMarks.map { ["x": $0.x, "y": $0.y, "z": $0.z, "rd": $0.rd] } : [],
                    ])
                }
            }
            renderer.camera = Shot.hero.camera(meta)
            renderer.setMarks([])
            renderer.setNormalVolume(nil)
            try write(render(renderer, size: size).png(), "ios_hero_nonormals_\(renderer.densitySampling.rawValue).png")
        }
        XCTAssertEqual(cameras.count, Shot.review.count)
        try write(JSONSerialization.data(withJSONObject: cameras, options: [.prettyPrinted, .sortedKeys]), "cameras.json")
    }

    // MARK: - Cameras

    private struct Shot {
        var name: String
        var yaw: Double = 36
        var pitch: Double = 18
        var radius: (VolumeMeta) -> Float = { Float($0.span[0] * 1.48) }
        var marked = false

        static let hero = Shot(name: "hero")
        static let close = Shot(name: "close", radius: RockCamera.minClearRadius)
        static let far = Shot(name: "far", radius: RockCamera.maxClearRadius)
        /// From below, the only side where all four live scars face the camera.
        static let marked = Shot(name: "marked", pitch: -52, marked: true)
        static let markedHero = Shot(name: "marked_hero", marked: true)
        static let review = [hero, close, far, marked, markedHero]

        func camera(_ meta: VolumeMeta) -> RockCamera {
            var camera = RockCamera.hero(meta: meta)
            camera.yaw = Float(yaw * .pi / 180)
            camera.pitch = Float(pitch * .pi / 180)
            camera.radius = radius(meta)
            camera.clampToClearBand(meta: meta)
            return camera
        }
    }

    private func pixelRays(_ camera: RockCamera, grid: Int) -> [(origin: SIMD3<Double>, direction: SIMD3<Double>)] {
        let view = CGSize(width: grid, height: grid)
        return (0..<grid * grid).map { i in
            camera.ray(viewSize: view, tap: CGPoint(x: Double(i % grid) + 0.5, y: Double(i / grid) + 0.5))
        }
    }

    private func pixelsPerUnit(depth: Double, size: Int) -> Double {
        Double(size) / (2 * depth * tan(16 * Double.pi / 180))
    }

    private func project(_ world: SIMD3<Double>, _ camera: RockCamera, size: Int) -> (SIMD2<Double>, depth: Double) {
        let offset = world - SIMD3<Double>(camera.position)
        let depth = simd_dot(offset, SIMD3<Double>(camera.forward))
        let scale = pixelsPerUnit(depth: depth, size: size)
        let half = Double(size) / 2
        return (
            SIMD2(
                half + simd_dot(offset, SIMD3<Double>(camera.right)) * scale,
                half - simd_dot(offset, SIMD3<Double>(camera.up)) * scale
            ),
            depth
        )
    }

    // MARK: - Renderers

    private func bundledAssets() async throws -> RockBundledSet {
        let assets = await RockBundledLoader.shared.load()
        guard assets.density.count == meta.densityCount,
              assets.color != nil, assets.normal != nil, assets.detail != nil
        else { throw RenderError.missingBundledVolume }
        return assets
    }

    private func makeRenderer(forceManual: Bool) async throws -> RockVolumeRenderer {
        let assets = try await bundledAssets()
        guard let renderer = RockVolumeRenderer(meta: meta, forceManualTrilinear: forceManual) else {
            throw RenderError.noMetalDevice
        }
        renderer.setDensity(assets.density, stamp: "genesis", meta: meta)
        renderer.setColorVolume(assets.color)
        renderer.setNormalVolume(assets.normal)
        renderer.setDetailPNG(assets.detail)
        return renderer
    }

    /// The device's own path first (when it can filter), then the forced A12-A16 path.
    private func frameRenderers() async throws -> [RockVolumeRenderer] {
        let automatic = try await makeRenderer(forceManual: false)
        guard automatic.densitySampling == .hardwareLinear else { return [automatic] }
        return [automatic, try await makeRenderer(forceManual: true)]
    }

    private func densityRenderers(_ density: [Float]) throws -> [RockVolumeRenderer] {
        var renderers: [RockVolumeRenderer] = []
        for manual in [false, true] {
            guard let renderer = RockVolumeRenderer(meta: meta, forceManualTrilinear: manual) else {
                throw RenderError.noMetalDevice
            }
            if renderers.contains(where: { $0.densitySampling == renderer.densitySampling }) { continue }
            renderer.setDensity(density, stamp: "probe", meta: meta)
            renderers.append(renderer)
        }
        return renderers
    }

    private func render(_ renderer: RockVolumeRenderer, size: Int) throws -> Frame {
        let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: size, height: size, mipmapped: false)
        descriptor.usage = [.renderTarget]
        descriptor.storageMode = .private
        let pass = MTLRenderPassDescriptor()
        guard let target = renderer.device.makeTexture(descriptor: descriptor),
              let pixels = renderer.device.makeBuffer(length: size * size * 4, options: .storageModeShared),
              let buffer = renderer.queue.makeCommandBuffer()
        else { throw RenderError.setup("offscreen target") }
        pass.colorAttachments[0].texture = target
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].storeAction = .store
        guard renderer.encodeFrame(into: buffer, pass: pass, size: CGSize(width: size, height: size)) else {
            throw RenderError.setup("the production pipeline did not encode")
        }
        guard let blit = buffer.makeBlitCommandEncoder() else { throw RenderError.setup("blit") }
        blit.copy(
            from: target,
            sourceSlice: 0,
            sourceLevel: 0,
            sourceOrigin: MTLOrigin(x: 0, y: 0, z: 0),
            sourceSize: MTLSize(width: size, height: size, depth: 1),
            to: pixels,
            destinationOffset: 0,
            destinationBytesPerRow: size * 4,
            destinationBytesPerImage: size * size * 4
        )
        blit.endEncoding()
        try finish(buffer)
        let bytes = pixels.contents().bindMemory(to: UInt8.self, capacity: size * size * 4)
        return Frame(size: size, bgra: Array(UnsafeBufferPointer(start: bytes, count: size * size * 4)))
    }

    /// The same frame with no stone in it.
    private func emptyFrame(_ renderer: RockVolumeRenderer, density: [Float], size: Int) throws -> Frame {
        renderer.setDensity([Float](repeating: 0, count: meta.densityCount), stamp: "empty", meta: meta)
        let frame = try render(renderer, size: size)
        renderer.setDensity(density, stamp: "genesis", meta: meta)
        return frame
    }

    /// Runs the shader's own march and density read. Returns (hit, distance, density at origin, 0).
    private func probe(_ renderer: RockVolumeRenderer, rays: [(SIMD3<Float>, SIMD3<Float>)]) throws -> [SIMD4<Float>] {
        _ = try render(renderer, size: 64) // uploads the density exactly as a frame does
        // Whole threadgroups write past the last ray, so both buffers are padded to a full one.
        let padded = (rays.count + 1023) / 1024 * 1024
        var packed = rays.flatMap { [SIMD4<Float>($0.0, 0), SIMD4<Float>($0.1, 0)] }
        packed += [SIMD4<Float>](repeating: .zero, count: (padded - rays.count) * 2)
        let stride = MemoryLayout<SIMD4<Float>>.stride
        guard let function = renderer.makeDensityFunction("rock_probe"),
              let density = renderer.densityTex,
              let input = renderer.device.makeBuffer(bytes: packed, length: packed.count * stride, options: .storageModeShared),
              let output = renderer.device.makeBuffer(length: padded * stride, options: .storageModeShared),
              let buffer = renderer.queue.makeCommandBuffer(),
              let encoder = buffer.makeComputeCommandEncoder()
        else { throw RenderError.setup("probe") }
        let pipeline = try renderer.device.makeComputePipelineState(function: function)
        var uniforms = renderer.makeUniforms(size: CGSize(width: 64, height: 64))
        encoder.setComputePipelineState(pipeline)
        encoder.setBuffer(input, offset: 0, index: 0)
        encoder.setBuffer(output, offset: 0, index: 1)
        encoder.setBytes(&uniforms, length: MemoryLayout<RockUniformsCPU>.stride, index: 2)
        encoder.setTexture(density, index: 0)
        let width = pipeline.threadExecutionWidth
        encoder.dispatchThreadgroups(
            MTLSize(width: (rays.count + width - 1) / width, height: 1, depth: 1),
            threadsPerThreadgroup: MTLSize(width: width, height: 1, depth: 1)
        )
        encoder.endEncoding()
        try finish(buffer)
        let values = output.contents().bindMemory(to: SIMD4<Float>.self, capacity: rays.count)
        return Array(UnsafeBufferPointer(start: values, count: rays.count))
    }

    private func finish(_ buffer: MTLCommandBuffer) throws {
        buffer.commit()
        buffer.waitUntilCompleted()
        guard buffer.status == .completed else {
            throw RenderError.commandBuffer(buffer.error.map { "\($0)" } ?? "status \(buffer.status.rawValue)")
        }
    }

    // MARK: - CPU reference

    /// Trilinear on voxel centres at (i + 0.5) / L with clamp-to-edge, written apart from the shader.
    private func trilinear(_ point: SIMD3<Double>, _ density: [Float]) -> Double {
        let L = meta.gridL
        let uvw = RockVolumeMath.worldToUVW(point: point, origin: meta.origin, span: meta.span)
        if uvw.min() < 0 || uvw.max() > 1 { return 0 }
        let p = uvw * Double(L) - 0.5
        let base = p.rounded(.down)
        var sum = 0.0
        for corner in 0..<8 {
            var weight = 1.0
            var index = 0
            var scale = 1
            for axis in 0..<3 {
                let step = (corner >> axis) & 1
                let fraction = p[axis] - base[axis]
                weight *= step == 1 ? fraction : 1 - fraction
                index += min(L - 1, max(0, Int(base[axis]) + step)) * scale
                scale *= L
            }
            sum += weight * Double(density[index])
        }
        return sum
    }

    private func referenceMarch(_ origin: SIMD3<Double>, _ direction: SIMD3<Double>, _ density: [Float]) -> Double? {
        let iso = meta.isoLevel
        guard let box = RockVolumeMath.hitAABB(
            origin: origin, direction: direction,
            bmin: RockVolumeMath.boxMin(meta), bmax: RockVolumeMath.boxMax(meta)
        ) else { return nil }
        let dt = simd_length(SIMD3(meta.span[0], meta.span[1], meta.span[2])) / 320
        var previous = trilinear(origin + direction * box.t0, density)
        var t = box.t0 + dt
        while t <= box.t1 {
            let value = trilinear(origin + direction * t, density)
            if previous < iso, value >= iso {
                var a = t - dt, b = t
                for _ in 0..<12 {
                    let m = 0.5 * (a + b)
                    if trilinear(origin + direction * m, density) >= iso { b = m } else { a = m }
                }
                return b
            }
            previous = value
            t += dt
        }
        return nil
    }

    // MARK: - Measurement

    /// For each cell where the masks differ, how far the nearest cell is where `picked` agrees with `drawn`.
    private func farthestDisagreement(_ drawn: [Bool], _ picked: [Bool], grid: Int) -> Double {
        var farthest = 0.0
        for i in drawn.indices where drawn[i] != picked[i] {
            let x = i % grid, y = i / grid
            var nearest = Double.infinity
            for v in max(0, y - 12)...min(grid - 1, y + 12) {
                for u in max(0, x - 12)...min(grid - 1, x + 12) where picked[v * grid + u] == drawn[i] {
                    nearest = min(nearest, hypot(Double(u - x), Double(v - y)))
                }
            }
            farthest = max(farthest, nearest)
        }
        return farthest
    }

    private func percentile(_ values: [Double], _ p: Double) -> Double {
        guard !values.isEmpty else { return .infinity }
        let sorted = values.sorted()
        return sorted[min(sorted.count - 1, Int(Double(sorted.count) * p))]
    }

    private func format(_ value: Double) -> String { String(format: "%.4f", value) }

    private func solidPNG(white: CGFloat) -> Data? {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        format.preferredRange = .standard
        return UIGraphicsImageRenderer(size: CGSize(width: 16, height: 16), format: format).pngData { context in
            UIColor(white: white, alpha: 1).setFill()
            context.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
        }
    }

    // MARK: - Output

    private static let outputDirectory: URL = {
        let path = ProcessInfo.processInfo.environment["DENT_RENDER_OUT"] ?? NSTemporaryDirectory() + "dent-render"
        return URL(fileURLWithPath: path, isDirectory: true)
    }()

    private func write(_ data: Data?, _ name: String) throws {
        guard let data else { throw RenderError.setup("PNG encoding \(name)") }
        try FileManager.default.createDirectory(at: Self.outputDirectory, withIntermediateDirectories: true)
        try data.write(to: Self.outputDirectory.appendingPathComponent(name))
    }

    private func report(_ line: String) {
        RenderReport.append(line, directory: Self.outputDirectory)
    }
}

/// Measured values, kept as a text file beside the PNGs because xcbeautify drops test output.
enum RenderReport {
    static func append(_ line: String, directory: URL? = nil) {
        print("RENDER-REPORT \(line)")
        let path = ProcessInfo.processInfo.environment["DENT_RENDER_OUT"] ?? NSTemporaryDirectory() + "dent-render"
        let folder = directory ?? URL(fileURLWithPath: path, isDirectory: true)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent("report.txt")
        let existing = (try? String(contentsOf: file, encoding: .utf8)) ?? ""
        try? (existing + line + "\n").write(to: file, atomically: true, encoding: .utf8)
    }
}

private struct Frame {
    let size: Int
    let bgra: [UInt8]

    var count: Int { size * size }

    /// Largest channel difference at pixel `i`, in 8-bit levels.
    func delta(_ other: Frame, _ i: Int) -> Int {
        (0..<3).map { abs(Int(bgra[i * 4 + $0]) - Int(other.bgra[i * 4 + $0])) }.max() ?? 0
    }

    func meanDelta(_ other: Frame) -> Double {
        Double((0..<count).map { delta(other, $0) }.reduce(0, +)) / Double(count)
    }

    func peakDelta(_ other: Frame, around center: SIMD2<Double>, radius: Double) -> Int {
        var peak = 0
        for y in 0..<size {
            for x in 0..<size where simd_length(SIMD2(Double(x) + 0.5, Double(y) + 0.5) - center) <= radius {
                peak = max(peak, delta(other, y * size + x))
            }
        }
        return peak
    }

    func png() -> Data? {
        guard let provider = CGDataProvider(data: Data(bgra) as CFData),
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let image = CGImage(
                  width: size, height: size, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: size * 4,
                  space: space,
                  bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue),
                  provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent
              )
        else { return nil }
        return UIImage(cgImage: image).pngData()
    }
}

/// SplitMix64, so every run probes the same points.
private struct SeededRandom: RandomNumberGenerator {
    var state: UInt64

    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}
