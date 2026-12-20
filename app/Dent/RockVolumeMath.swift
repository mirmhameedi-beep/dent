import Foundation
import simd

/// World AABB and density sampling for the Option A 72^3 volume.
/// Density order is `three_data3d_xyz_i_fastest` (i/x fastest): index = i + j*L + k*L*L.
enum RockVolumeMath {
    struct AABBHit: Equatable {
        var t0: Double
        var t1: Double
    }

    static func worldToUVW(point: SIMD3<Double>, origin: [Double], span: [Double]) -> SIMD3<Double> {
        SIMD3(
            (point.x - origin[0]) / span[0],
            (point.y - origin[1]) / span[1],
            (point.z - origin[2]) / span[2]
        )
    }

    static func uvwToWorld(u: Double, v: Double, w: Double, origin: [Double], span: [Double]) -> SIMD3<Double> {
        SIMD3(
            origin[0] + u * span[0],
            origin[1] + v * span[1],
            origin[2] + w * span[2]
        )
    }

    /// Same mapping as website `dents.js` `addMarkAtWorld`.
    static func worldToVoxel(point: SIMD3<Double>, origin: [Double], span: [Double], gridL: Int) -> SIMD3<Double> {
        let L = Double(gridL)
        return SIMD3(
            ((point.x - origin[0]) / span[0]) * L - 0.5,
            ((point.y - origin[1]) / span[1]) * L - 0.5,
            ((point.z - origin[2]) / span[2]) * L - 0.5
        )
    }

    static func voxelIndex(i: Int, j: Int, k: Int, gridL: Int) -> Int {
        i + j * gridL + k * gridL * gridL
    }

    /// Nearest-voxel sample used by website `pickIsoHit` / `sampleDens`.
    static func sampleDensNearest(
        x: Double,
        y: Double,
        z: Double,
        density: [Float],
        meta: VolumeMeta
    ) -> Double {
        let L = meta.gridL
        guard density.count == meta.densityCount, meta.isUsable else { return 0 }
        let tx = (x - meta.origin[0]) / meta.span[0]
        let ty = (y - meta.origin[1]) / meta.span[1]
        let tz = (z - meta.origin[2]) / meta.span[2]
        if tx < 0 || ty < 0 || tz < 0 || tx > 1 || ty > 1 || tz > 1 { return 0 }
        let i = min(L - 1, max(0, Int(floor(tx * Double(L)))))
        let j = min(L - 1, max(0, Int(floor(ty * Double(L)))))
        let k = min(L - 1, max(0, Int(floor(tz * Double(L)))))
        return Double(density[voxelIndex(i: i, j: j, k: k, gridL: L)])
    }

    /// Camera ray vs world AABB. Matches website `hitAabb`.
    static func hitAABB(
        origin: SIMD3<Double>,
        direction: SIMD3<Double>,
        bmin: SIMD3<Double>,
        bmax: SIMD3<Double>
    ) -> AABBHit? {
        var t0 = 0.0
        var t1 = Double.infinity
        let axes: [(Double, Double, Double, Double)] = [
            (origin.x, direction.x, bmin.x, bmax.x),
            (origin.y, direction.y, bmin.y, bmax.y),
            (origin.z, direction.z, bmin.z, bmax.z),
        ]
        for (ro, rd, lo, hi) in axes {
            let inv = 1.0 / (rd == 0 ? 1e-12 : rd)
            var tmin = (lo - ro) * inv
            var tmax = (hi - ro) * inv
            if tmin > tmax { swap(&tmin, &tmax) }
            t0 = max(t0, tmin)
            t1 = min(t1, tmax)
            if t1 < t0 { return nil }
        }
        return AABBHit(t0: t0, t1: t1)
    }

    static func boxMin(_ meta: VolumeMeta) -> SIMD3<Double> {
        SIMD3(meta.origin[0], meta.origin[1], meta.origin[2])
    }

    static func boxMax(_ meta: VolumeMeta) -> SIMD3<Double> {
        SIMD3(
            meta.origin[0] + meta.span[0],
            meta.origin[1] + meta.span[1],
            meta.origin[2] + meta.span[2]
        )
    }
}
