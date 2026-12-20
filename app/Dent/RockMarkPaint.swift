import Foundation
import simd

/// Display-only scar paint. Marks never mutate density.
/// Caps and same-spot rule match website `dents.js`.
enum RockMarkPaint {
    static let sameSpot = 0.55
    static let rd0 = 0.14
    static let rd1 = 0.65
    static let rdMax = 0.7
    static let curve = 0.6
    static let maxMarks = 256

    struct PaintMark: Equatable {
        var x: Double
        var y: Double
        var z: Double
        var rd: Double
        var str: Double
    }

    static func radius(forToolK toolK: Int) -> Double {
        let t = toolK >= 1000 ? 0.95 : toolK >= 100 ? 0.42 : 0.08
        let tc = pow(t, curve)
        return rd0 + (rd1 - rd0) * tc
    }

    static func strength(forToolK toolK: Int) -> Double {
        toolK >= 1000 ? 1e-1 : toolK >= 100 ? 1e-2 : 1e-3
    }

    static func clampRD(_ rd: Double) -> Double {
        min(rd1, max(0, rd))
    }

    /// Stamp at a world hit. Returns true when a new hole is added.
    @discardableResult
    static func addMarkAtWorld(
        marks: inout [PaintMark],
        point: SIMD3<Double>,
        origin: [Double],
        span: [Double],
        gridL: Int,
        toolK: Int
    ) -> Bool {
        let voxel = RockVolumeMath.worldToVoxel(point: point, origin: origin, span: span, gridL: gridL)
        let incoming = PaintMark(
            x: voxel.x,
            y: voxel.y,
            z: voxel.z,
            rd: radius(forToolK: toolK),
            str: strength(forToolK: toolK)
        )
        return addMark(marks: &marks, incoming)
    }

    /// Nearby hits each get a hole. Only a re-hit within `sameSpot` voxels upgrades size in place.
    @discardableResult
    static func addMark(marks: inout [PaintMark], _ incoming: PaintMark) -> Bool {
        let same2 = sameSpot * sameSpot
        for i in marks.indices {
            let dx = marks[i].x - incoming.x
            let dy = marks[i].y - incoming.y
            let dz = marks[i].z - incoming.z
            if dx * dx + dy * dy + dz * dz <= same2 {
                if incoming.rd > marks[i].rd {
                    marks[i].rd = min(rd1, marks[i].rd + (incoming.rd - marks[i].rd) * 0.4)
                }
                if incoming.str > marks[i].str {
                    marks[i].str = incoming.str
                }
                return false
            }
        }
        if marks.count >= maxMarks { return false }
        marks.append(
            PaintMark(
                x: incoming.x,
                y: incoming.y,
                z: incoming.z,
                rd: clampRD(incoming.rd),
                str: incoming.str
            )
        )
        return true
    }

    static func fromStoreMarks(_ marks: [RockMark]) -> [PaintMark] {
        marks.prefix(maxMarks).map {
            PaintMark(x: $0.x, y: $0.y, z: $0.z, rd: clampRD($0.rd), str: 0)
        }
    }

    static func packedList(_ marks: [PaintMark]) -> [Float] {
        var list = [Float](repeating: 0, count: maxMarks * 4)
        let n = min(marks.count, maxMarks)
        for i in 0..<n {
            let o = i * 4
            list[o] = Float(marks[i].x)
            list[o + 1] = Float(marks[i].y)
            list[o + 2] = Float(marks[i].z)
            list[o + 3] = Float(marks[i].rd)
        }
        return list
    }
}
