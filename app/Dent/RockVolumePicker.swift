import Foundation
import simd

/// ISO 120 pick: camera ray vs world AABB, then march density. Miss returns nil.
/// Matches website `pickIsoHit` (nearest density, 220 steps, no +Y fallback aim).
enum RockVolumePicker {
    static let marchSteps = 220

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
        let bmin = RockVolumeMath.boxMin(meta)
        let bmax = RockVolumeMath.boxMax(meta)
        guard let box = RockVolumeMath.hitAABB(origin: rayOrigin, direction: rd, bmin: bmin, bmax: bmax) else {
            return nil
        }
        let dt = max(1e-4, (box.t1 - box.t0) / Double(marchSteps))
        var prev = RockVolumeMath.sampleDensNearest(
            x: rayOrigin.x + rd.x * box.t0,
            y: rayOrigin.y + rd.y * box.t0,
            z: rayOrigin.z + rd.z * box.t0,
            density: density,
            meta: meta
        )
        var t = box.t0 + dt
        while t <= box.t1 {
            let p = rayOrigin + rd * t
            let dens = RockVolumeMath.sampleDensNearest(
                x: p.x, y: p.y, z: p.z, density: density, meta: meta
            )
            if prev < meta.isoLevel && dens >= meta.isoLevel {
                let u = min(1, max(0, (p.x - meta.origin[0]) / meta.span[0]))
                let v = min(1, max(0, (p.y - meta.origin[1]) / meta.span[1]))
                let w = min(1, max(0, (p.z - meta.origin[2]) / meta.span[2]))
                return RockIsoHit(
                    u: u,
                    v: v,
                    w: w,
                    originWorld: [rayOrigin.x, rayOrigin.y, rayOrigin.z],
                    dirWorld: [rd.x, rd.y, rd.z],
                    point: [p.x, p.y, p.z]
                )
            }
            prev = dens
            t += dt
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
