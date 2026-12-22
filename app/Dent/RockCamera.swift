import Foundation
import simd
import CoreGraphics

/// Orbit camera matching the website hero framing (FOV 32, three-quarter elevated).
struct RockCamera: Equatable {
    var target: SIMD3<Float>
    var yaw: Float
    var pitch: Float
    var radius: Float
    var fovYDegrees: Float = 32

    static func hero(meta: VolumeMeta) -> RockCamera {
        let origin = meta.origin
        let span = meta.span
        let target = SIMD3<Float>(
            Float(origin[0] + span[0] * 0.5),
            Float(origin[1] + span[1] * 0.38),
            Float(origin[2] + span[2] * 0.5)
        )
        let elev = Float(18.0 * Double.pi / 180.0)
        let azim = Float(36.0 * Double.pi / 180.0)
        let radius = Float(max(span[0], max(span[1], span[2])) * 1.48)
        var camera = RockCamera(target: target, yaw: azim, pitch: elev, radius: radius)
        camera.clampToClearBand(meta: meta)
        return camera
    }

    /// Website clear band: closest `(R*1.05)/1.3`, farthest `R*2.45`, `R` = rock span.
    static func rockSpan(_ meta: VolumeMeta) -> Float {
        Float(max(meta.span[0], max(meta.span[1], meta.span[2])))
    }

    static func minClearRadius(meta: VolumeMeta) -> Float {
        (rockSpan(meta) * 1.05) / 1.3
    }

    static func maxClearRadius(meta: VolumeMeta) -> Float {
        rockSpan(meta) * 2.45
    }

    mutating func clampToClearBand(meta: VolumeMeta) {
        let lo = Self.minClearRadius(meta: meta)
        let hi = Self.maxClearRadius(meta: meta)
        radius = min(hi, max(lo, radius))
    }

    mutating func zoom(scale: Float, meta: VolumeMeta) {
        guard scale > 1e-4 else { return }
        radius /= scale
        clampToClearBand(meta: meta)
    }

    var position: SIMD3<Float> {
        let cp = cos(pitch)
        return target + SIMD3(
            radius * sin(yaw) * cp,
            radius * sin(pitch),
            radius * cos(yaw) * cp
        )
    }

    var forward: SIMD3<Float> { simd_normalize(target - position) }

    var right: SIMD3<Float> {
        let worldUp = SIMD3<Float>(0, 1, 0)
        var r = simd_cross(forward, worldUp)
        if simd_length(r) < 1e-5 {
            r = simd_cross(forward, SIMD3<Float>(0, 0, 1))
        }
        return simd_normalize(r)
    }

    var up: SIMD3<Float> { simd_normalize(simd_cross(right, forward)) }

    mutating func orbit(dx: Float, dy: Float) {
        yaw += dx * 0.01
        pitch = min(1.45, max(-1.45, pitch + dy * 0.008))
    }

    func ray(viewSize: CGSize, tap: CGPoint) -> (origin: SIMD3<Double>, direction: SIMD3<Double>) {
        let w = max(Double(viewSize.width), 1)
        let h = max(Double(viewSize.height), 1)
        let ndcX = (Double(tap.x) / w) * 2 - 1
        let ndcY = 1 - (Double(tap.y) / h) * 2
        let aspect = w / h
        let tanHalf = tan(Double(fovYDegrees) * .pi / 360)
        let dir = SIMD3<Double>(Double(forward.x), Double(forward.y), Double(forward.z))
            + ndcX * aspect * tanHalf * SIMD3<Double>(Double(right.x), Double(right.y), Double(right.z))
            + ndcY * tanHalf * SIMD3<Double>(Double(up.x), Double(up.y), Double(up.z))
        let origin = SIMD3<Double>(Double(position.x), Double(position.y), Double(position.z))
        return (origin, simd_normalize(dir))
    }
}
