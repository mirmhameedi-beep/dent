import Foundation
import simd

/// Where a tap meets the rock.
///
/// Same surface and same cell-by-cell walk as the server's raycast (backend/physics/raycast.py):
/// trilinear density on voxel centres, zero outside the grid, first point at or above ISO. The ray
/// is rounded as the server rounds it, because a grazing ray can meet a different ridge without that.
/// The server still decides every strike. The website's iso-pick.js is the same algorithm.
enum RockVolumePicker {
    /// The server's fixed-point scale.
    private static let fix = 65536.0
    private static let bisections = 40

    static func pickIsoHit(
        rayOrigin: SIMD3<Double>,
        rayDirection: SIMD3<Double>,
        density: [Float],
        meta: VolumeMeta
    ) -> RockIsoHit? {
        guard meta.isUsable, density.count == meta.densityCount else { return nil }
        let dirLen = simd_length(rayDirection)
        guard dirLen > 1e-12 else { return nil }
        let rd = rayDirection / dirLen
        let start = (rayOrigin * fix).rounded(.toNearestOrAwayFromZero) / fix
        let step = (rd * fix).rounded(.toNearestOrAwayFromZero) / fix
        guard let t = distance(origin: start, direction: step, density: density, meta: meta) else {
            return nil
        }
        let p = start + step * t
        let uvw = RockVolumeMath.worldToUVW(point: p, origin: meta.origin, span: meta.span)
        return RockIsoHit(
            u: min(1, max(0, uvw.x)),
            v: min(1, max(0, uvw.y)),
            w: min(1, max(0, uvw.z)),
            originWorld: [rayOrigin.x, rayOrigin.y, rayOrigin.z],
            dirWorld: [rd.x, rd.y, rd.z],
            point: [p.x, p.y, p.z]
        )
    }

    /// Multiple of `direction` from `origin` to the rock, or nil for a miss.
    private static func distance(
        origin: SIMD3<Double>,
        direction: SIMD3<Double>,
        density: [Float],
        meta: VolumeMeta
    ) -> Double? {
        let L = meta.gridL
        let size = Double(L)
        let iso = Double(meta.isoLevel)
        // Voxel coordinates: node i sits exactly at i.
        let p = RockVolumeMath.worldToVoxel(point: origin, origin: meta.origin, span: meta.span, gridL: L)
        let v = SIMD3<Double>(
            direction.x / meta.span[0] * size,
            direction.y / meta.span[1] * size,
            direction.z / meta.span[2] * size
        )

        var t = 0.0
        var tEnd = Double.infinity
        for a in 0..<3 {
            if v[a] == 0 {
                if p[a] < -1 || p[a] > size { return nil }
                continue
            }
            let t0 = (-1 - p[a]) / v[a]
            let t1 = (size - p[a]) / v[a]
            t = max(t, min(t0, t1))
            tEnd = min(tEnd, max(t0, t1))
        }
        guard t < tEnd, tEnd.isFinite else { return nil }

        var cell = SIMD3<Int>(0, 0, 0)
        for a in 0..<3 {
            let x = p[a] + v[a] * t
            let i = x.rounded(.down)
            cell[a] = Int(i) - (v[a] < 0 && x == i ? 1 : 0)
        }
        func nextPlane(_ a: Int) -> Double {
            if v[a] == 0 { return .infinity }
            let plane = Double(cell[a] + (v[a] > 0 ? 1 : 0))
            return (plane - p[a]) / v[a]
        }
        var next = SIMD3<Double>(nextPlane(0), nextPlane(1), nextPlane(2))

        return density.withUnsafeBufferPointer { grid -> Double? in
            func at(_ i: Int, _ j: Int, _ k: Int) -> Double {
                if i < 0 || j < 0 || k < 0 || i >= L || j >= L || k >= L { return 0 }
                return Double(grid[RockVolumeMath.voxelIndex(i: i, j: j, k: k, gridL: L)])
            }
            func inCell(_ time: Double) -> SIMD3<Double> {
                let corner = SIMD3<Double>(Double(cell.x), Double(cell.y), Double(cell.z))
                return simd_clamp(p + v * time - corner, SIMD3(repeating: 0), SIMD3(repeating: 1))
            }

            for _ in 0..<(4 * L + 32) {
                let tOut = max(t, min(next.min(), tEnd))
                let (i, j, k) = (cell.x, cell.y, cell.z)
                let d000 = at(i, j, k)
                let d100 = at(i + 1, j, k)
                let d010 = at(i, j + 1, k)
                let d110 = at(i + 1, j + 1, k)
                let d001 = at(i, j, k + 1)
                let d101 = at(i + 1, j, k + 1)
                let d011 = at(i, j + 1, k + 1)
                let d111 = at(i + 1, j + 1, k + 1)
                // Trilinear density never exceeds its largest corner.
                let lower = max(d000, d100, d010, d110)
                let upper = max(d001, d101, d011, d111)
                if max(lower, upper) >= iso {
                    let q = inCell(t)
                    let d = inCell(tOut) - q
                    // density = d000 + dot(k1, q) + dot(k2, (xy, xz, yz)) + k3 * xyz
                    let k1 = SIMD3<Double>(d100 - d000, d010 - d000, d001 - d000)
                    let kxy = d110 - d100 - d010 + d000
                    let kxz = d101 - d100 - d001 + d000
                    let kyz = d011 - d010 - d001 + d000
                    let k2 = SIMD3<Double>(kxy, kxz, kyz)
                    let k3 = d111 - d110 - d101 - d011 + d100 + d010 + d001 - d000

                    let qq = SIMD3<Double>(q.x * q.y, q.x * q.z, q.y * q.z)
                    let dd = SIMD3<Double>(d.x * d.y, d.x * d.z, d.y * d.z)
                    let qdXY = q.x * d.y + q.y * d.x
                    let qdXZ = q.x * d.z + q.z * d.x
                    let qdYZ = q.y * d.z + q.z * d.y
                    let qd = SIMD3<Double>(qdXY, qdXZ, qdYZ)
                    let linear3 = d.x * qq.z + d.y * qq.y + d.z * qq.x
                    let square3 = q.x * dd.z + q.y * dd.y + q.z * dd.x

                    let c0 = d000 + simd_dot(k1, q) + simd_dot(k2, qq) + k3 * q.x * qq.z
                    let c1 = simd_dot(k1, d) + simd_dot(k2, qd) + k3 * linear3
                    let c2 = simd_dot(k2, dd) + k3 * square3
                    let c3 = k3 * d.x * dd.z
                    if let s = firstCrossing(c0, c1, c2, c3, iso: iso) {
                        return t + (tOut - t) * s
                    }
                }
                if tOut >= tEnd { return nil }
                for a in 0..<3 where next[a] <= tOut {
                    cell[a] += v[a] > 0 ? 1 : -1
                    next[a] = nextPlane(a)
                }
                t = tOut
            }
            return nil
        }
    }

    /// First s in 0...1 where c3 s^3 + c2 s^2 + c1 s + c0 >= iso.
    private static func firstCrossing(_ c0: Double, _ c1: Double, _ c2: Double, _ c3: Double, iso: Double) -> Double? {
        func f(_ s: Double) -> Double { ((c3 * s + c2) * s + c1) * s + c0 }
        if c0 >= iso { return 0 }
        // Between turning points the cubic is monotone, so each piece crosses at most once.
        var ends: [Double] = []
        let a = 3 * c3
        let b = 2 * c2
        if a != 0 {
            let disc = b * b - 4 * a * c1
            if disc >= 0 {
                let root = disc.squareRoot()
                ends = [(-b - root) / (2 * a), (-b + root) / (2 * a)]
            }
        } else if b != 0 {
            ends = [-c1 / b]
        }
        ends = ends.filter { $0 > 0 && $0 < 1 }.sorted()
        ends.append(1)
        var lo = 0.0
        for end in ends {
            if f(end) >= iso {
                var hi = end
                for _ in 0..<bisections {
                    let mid = 0.5 * (lo + hi)
                    if f(mid) >= iso { hi = mid } else { lo = mid }
                }
                return hi
            }
            lo = end
        }
        return nil
    }

    /// Tap path: a miss must not become a strike. No +Y fallback aim.
    static func strikeAim(from hit: RockIsoHit?, toolK: Int) -> StrikeAim? {
        guard let hit else { return nil }
        return StrikeAim(
            u: hit.u,
            v: hit.v,
            w: hit.w,
            toolK: toolK,
            originWorld: hit.originWorld,
            dirWorld: hit.dirWorld
        )
    }
}
