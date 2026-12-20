import XCTest
import simd
@testable import Dent

final class RockVolumePickTests: XCTestCase {
    private let meta = VolumeMeta.frozenGenesis

    func testWorldBoxMappingUsesOriginAndSpan() {
        let origin = meta.origin
        let span = meta.span
        let minCorner = SIMD3(origin[0], origin[1], origin[2])
        let maxCorner = SIMD3(origin[0] + span[0], origin[1] + span[1], origin[2] + span[2])
        let mid = SIMD3(
            origin[0] + span[0] * 0.5,
            origin[1] + span[1] * 0.5,
            origin[2] + span[2] * 0.5
        )

        let uvw0 = RockVolumeMath.worldToUVW(point: minCorner, origin: origin, span: span)
        XCTAssertEqual(uvw0.x, 0, accuracy: 1e-12)
        XCTAssertEqual(uvw0.y, 0, accuracy: 1e-12)
        XCTAssertEqual(uvw0.z, 0, accuracy: 1e-12)

        let uvw1 = RockVolumeMath.worldToUVW(point: maxCorner, origin: origin, span: span)
        XCTAssertEqual(uvw1.x, 1, accuracy: 1e-12)
        XCTAssertEqual(uvw1.y, 1, accuracy: 1e-12)
        XCTAssertEqual(uvw1.z, 1, accuracy: 1e-12)

        let uvwM = RockVolumeMath.worldToUVW(point: mid, origin: origin, span: span)
        XCTAssertEqual(uvwM.x, 0.5, accuracy: 1e-12)
        XCTAssertEqual(uvwM.y, 0.5, accuracy: 1e-12)
        XCTAssertEqual(uvwM.z, 0.5, accuracy: 1e-12)

        let voxel = RockVolumeMath.worldToVoxel(point: mid, origin: origin, span: span, gridL: meta.gridL)
        XCTAssertEqual(voxel.x, 0.5 * Double(meta.gridL) - 0.5, accuracy: 1e-9)
        XCTAssertEqual(voxel.y, 0.5 * Double(meta.gridL) - 0.5, accuracy: 1e-9)
        XCTAssertEqual(voxel.z, 0.5 * Double(meta.gridL) - 0.5, accuracy: 1e-9)

        let roundTrip = RockVolumeMath.uvwToWorld(u: 0.25, v: 0.5, w: 0.75, origin: origin, span: span)
        let back = RockVolumeMath.worldToUVW(point: roundTrip, origin: origin, span: span)
        XCTAssertEqual(back.x, 0.25, accuracy: 1e-12)
        XCTAssertEqual(back.y, 0.5, accuracy: 1e-12)
        XCTAssertEqual(back.z, 0.75, accuracy: 1e-12)

        XCTAssertEqual(meta.gridL, 72)
        XCTAssertEqual(meta.isoLevel, 120)
        XCTAssertEqual(meta.densityByteCount, 1_492_992)
        XCTAssertEqual(RockVolumeMath.voxelIndex(i: 1, j: 0, k: 0, gridL: 72), 1)
        XCTAssertEqual(RockVolumeMath.voxelIndex(i: 0, j: 1, k: 0, gridL: 72), 72)
        XCTAssertEqual(RockVolumeMath.voxelIndex(i: 0, j: 0, k: 1, gridL: 72), 72 * 72)
    }

    func testIsoPickHitsSyntheticDensityBlob() {
        let density = blobDensity()
        let origin = SIMD3(0.0, 0.0, 3.2)
        let direction = SIMD3(0.0, 0.0, -1.0)
        let hit = RockVolumePicker.pickIsoHit(
            rayOrigin: origin,
            rayDirection: direction,
            density: density,
            meta: meta
        )
        XCTAssertNotNil(hit)
        guard let hit else { return }
        XCTAssertGreaterThan(hit.u, 0.2)
        XCTAssertLessThan(hit.u, 0.8)
        XCTAssertGreaterThan(hit.v, 0.2)
        XCTAssertLessThan(hit.v, 0.8)
        XCTAssertGreaterThan(hit.w, 0.5)
        XCTAssertEqual(hit.originWorld[0], origin.x, accuracy: 1e-12)
        XCTAssertEqual(hit.originWorld[1], origin.y, accuracy: 1e-12)
        XCTAssertEqual(hit.originWorld[2], origin.z, accuracy: 1e-12)
        XCTAssertEqual(hit.dirWorld[0], 0, accuracy: 1e-12)
        XCTAssertEqual(hit.dirWorld[1], 0, accuracy: 1e-12)
        XCTAssertEqual(hit.dirWorld[2], -1, accuracy: 1e-12)

        let aim = RockVolumePicker.strikeAim(from: hit, toolK: 1)
        XCTAssertNotNil(aim)
        XCTAssertEqual(aim?.toolK, 1)
        XCTAssertEqual(aim?.originWorld, hit.originWorld)
        XCTAssertEqual(aim?.dirWorld, hit.dirWorld)
        XCTAssertEqual(aim?.u, hit.u)
        XCTAssertEqual(aim?.v, hit.v)
        XCTAssertEqual(aim?.w, hit.w)
    }

    func testMissOutsideAABBIsRejectedAndDoesNotStrike() {
        let density = blobDensity()
        let hit = RockVolumePicker.pickIsoHit(
            rayOrigin: SIMD3(8.0, 8.0, 8.0),
            rayDirection: SIMD3(1.0, 0.0, 0.0),
            density: density,
            meta: meta
        )
        XCTAssertNil(hit)
        XCTAssertNil(RockVolumePicker.strikeAim(from: hit, toolK: 1))
    }

    func testMissWithoutISOCrossIsRejectedAndDoesNotStrike() {
        let empty = [Float](repeating: 0, count: meta.densityCount)
        let hit = RockVolumePicker.pickIsoHit(
            rayOrigin: SIMD3(0.0, 0.0, 3.2),
            rayDirection: SIMD3(0.0, 0.0, -1.0),
            density: empty,
            meta: meta
        )
        XCTAssertNil(hit)
        XCTAssertNil(RockVolumePicker.strikeAim(from: hit, toolK: 100))
    }

    func testMarkPaintSameSpotUpgradesAndNearbyAddsHole() {
        var marks: [RockMarkPaint.PaintMark] = []
        let origin = meta.origin
        let span = meta.span
        let first = SIMD3(0.0, 0.0, 0.0)
        let added = RockMarkPaint.addMarkAtWorld(
            marks: &marks,
            point: first,
            origin: origin,
            span: span,
            gridL: meta.gridL,
            toolK: 1
        )
        XCTAssertTrue(added)
        XCTAssertEqual(marks.count, 1)
        let locked = marks[0]
        let chiselRD = marks[0].rd

        let voxel =  span[0] / Double(meta.gridL)
        let same = SIMD3(voxel * 0.20, 0.0, 0.0)
        let upgraded = RockMarkPaint.addMarkAtWorld(
            marks: &marks,
            point: same,
            origin: origin,
            span: span,
            gridL: meta.gridL,
            toolK: 1000
        )
        XCTAssertFalse(upgraded)
        XCTAssertEqual(marks.count, 1)
        XCTAssertEqual(marks[0].x, locked.x, accuracy: 1e-12)
        XCTAssertEqual(marks[0].y, locked.y, accuracy: 1e-12)
        XCTAssertEqual(marks[0].z, locked.z, accuracy: 1e-12)
        XCTAssertGreaterThan(marks[0].rd, chiselRD)
        XCTAssertLessThanOrEqual(marks[0].rd, RockMarkPaint.rd1)
        XCTAssertGreaterThanOrEqual(RockMarkPaint.rdMax, RockMarkPaint.rd1)

        let far = SIMD3(voxel * 2.0, 0.0, 0.0)
        let second = RockMarkPaint.addMarkAtWorld(
            marks: &marks,
            point: far,
            origin: origin,
            span: span,
            gridL: meta.gridL,
            toolK: 1
        )
        XCTAssertTrue(second)
        XCTAssertEqual(marks.count, 2)
        XCTAssertEqual(marks[0].x, locked.x, accuracy: 1e-12)
    }

    func testAuthoritativeMarkRDIsCapped() {
        var marks: [RockMarkPaint.PaintMark] = []
        let added = RockMarkPaint.addMark(
            marks: &marks,
            RockMarkPaint.PaintMark(x: 10, y: 10, z: 10, rd: 0.9, str: 1)
        )
        XCTAssertTrue(added)
        XCTAssertEqual(marks[0].rd, RockMarkPaint.rd1)
        XCTAssertEqual(RockMarkPaint.rdMax, 0.7)
        XCTAssertEqual(RockMarkPaint.sameSpot, 0.55)
    }

    private func blobDensity() -> [Float] {
        let L = meta.gridL
        var density = [Float](repeating: 0, count: meta.densityCount)
        let cx = Double(L) * 0.5
        let cy = Double(L) * 0.5
        let cz = Double(L) * 0.5
        let radius = 10.0
        for k in 0..<L {
            for j in 0..<L {
                for i in 0..<L {
                    let dx = Double(i) + 0.5 - cx
                    let dy = Double(j) + 0.5 - cy
                    let dz = Double(k) + 0.5 - cz
                    if dx * dx + dy * dy + dz * dz <= radius * radius {
                        density[RockVolumeMath.voxelIndex(i: i, j: j, k: k, gridL: L)] = 200
                    }
                }
            }
        }
        return density
    }
}
