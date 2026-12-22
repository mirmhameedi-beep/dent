import CryptoKit
import Foundation

enum RockAPIError: Error {
    case invalidURL
    case httpStatus(Int)
    case malformed
}

enum RockTimeout {
    /// Render Free can sleep ~15 min and take about a minute to wake.
    static let request: TimeInterval = 90
    static let resource: TimeInterval = 180
}

enum RockSession {
    static func make() -> URLSession {
        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = RockTimeout.request
        config.timeoutIntervalForResource = RockTimeout.resource
        config.waitsForConnectivity = true
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: config)
    }
}

struct RockHTTPResponse {
    var status: Int
    var data: Data
    var headers: [AnyHashable: Any]

    func header(_ name: String) -> String? {
        if let value = headers[name] as? String { return value }
        let lowered = name.lowercased()
        for (key, value) in headers {
            if String(describing: key).lowercased() == lowered {
                return value as? String
            }
        }
        return nil
    }

    func int64Header(_ name: String) -> Int64? {
        guard let raw = header(name)?.trimmingCharacters(in: .whitespacesAndNewlines),
              let value = Int64(raw) else { return nil }
        return value
    }

    func intHeader(_ name: String) -> Int? {
        guard let raw = header(name)?.trimmingCharacters(in: .whitespacesAndNewlines),
              let value = Int(raw) else { return nil }
        return value
    }
}

enum RockJSON {
    static func object(_ data: Data) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    static func int64(_ value: Any?) -> Int64? {
        if let number = value as? NSNumber { return number.int64Value }
        if let value = value as? Int64 { return value }
        if let value = value as? Int { return Int64(value) }
        if let value = value as? Double { return Int64(value) }
        if let value = value as? String { return Int64(value) }
        return nil
    }

    static func int(_ value: Any?) -> Int? {
        int64(value).map { Int($0) }
    }

    static func double(_ value: Any?) -> Double? {
        if let number = value as? NSNumber { return number.doubleValue }
        if let value = value as? Double { return value }
        if let value = value as? Int { return Double(value) }
        if let value = value as? String { return Double(value) }
        return nil
    }

    static func bool(_ value: Any?) -> Bool? {
        if let value = value as? Bool { return value }
        if let number = value as? NSNumber { return number.boolValue }
        return nil
    }

    static func doubles(_ value: Any?) -> [Double]? {
        guard let array = value as? [Any] else { return nil }
        let parsed = array.compactMap { double($0) }
        return parsed.count == array.count ? parsed : nil
    }

    static func marks(_ value: Any?) -> [RockMark]? {
        guard let array = value as? [Any] else { return nil }
        var marks: [RockMark] = []
        marks.reserveCapacity(array.count)
        for item in array {
            guard let dict = item as? [String: Any],
                  let x = double(dict["x"]),
                  let y = double(dict["y"]),
                  let z = double(dict["z"]),
                  let rd = double(dict["rd"]) else { return nil }
            marks.append(RockMark(x: x, y: y, z: z, rd: rd))
        }
        return marks
    }
}

enum DensityCodec {
    static func floats(from data: Data, expectedCount: Int = RockGrid.densityCount) -> [Float]? {
        guard data.count == expectedCount * 4 else { return nil }
        var values = [Float](repeating: 0, count: expectedCount)
        values.withUnsafeMutableBytes { dest in
            data.copyBytes(to: dest)
        }
        return values
    }

    static func encodeFloats(_ values: [Float]) -> Data {
        values.withUnsafeBytes { Data($0) }
    }

    static func delta(from data: Data, count: Int) -> (indices: [UInt32], values: [Float])? {
        guard count >= 0, data.count == count * 8 else { return nil }
        var indices = [UInt32](repeating: 0, count: count)
        var values = [Float](repeating: 0, count: count)
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            for i in 0..<count {
                var index: UInt32 = 0
                memcpy(&index, base.advanced(by: i * 4), 4)
                indices[i] = UInt32(littleEndian: index)
            }
            let valueOffset = count * 4
            for i in 0..<count {
                var bits: UInt32 = 0
                memcpy(&bits, base.advanced(by: valueOffset + i * 4), 4)
                values[i] = Float(bitPattern: UInt32(littleEndian: bits))
            }
        }
        return (indices, values)
    }

    static func encodeDelta(indices: [UInt32], values: [Float]) -> Data {
        precondition(indices.count == values.count)
        var data = Data(count: indices.count * 8)
        data.withUnsafeMutableBytes { raw in
            guard let base = raw.baseAddress else { return }
            for (i, index) in indices.enumerated() {
                var le = index.littleEndian
                memcpy(base.advanced(by: i * 4), &le, 4)
            }
            let valueOffset = indices.count * 4
            for (i, value) in values.enumerated() {
                var le = value.bitPattern.littleEndian
                memcpy(base.advanced(by: valueOffset + i * 4), &le, 4)
            }
        }
        return data
    }
}

final class RockAPI: @unchecked Sendable {
    let baseURL: URL
    let session: URLSession

    init(baseURL: URL = API.baseURL, session: URLSession = RockSession.make()) {
        self.baseURL = baseURL
        self.session = session
    }

    func url(_ path: String, query: [URLQueryItem] = []) -> URL? {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            return nil
        }
        let trimmed = path.hasPrefix("/") ? String(path.dropFirst()) : path
        let existing = components.path == "/" ? "" : components.path
        components.path = existing + "/" + trimmed
        if !query.isEmpty {
            components.queryItems = query
        }
        return components.url
    }

    func get(_ path: String, query: [URLQueryItem] = [], timeout: TimeInterval = RockTimeout.request) async throws -> RockHTTPResponse {
        guard let url = url(path, query: query) else { throw RockAPIError.invalidURL }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "GET"
        return try await send(request)
    }

    func postJSON(_ path: String, body: [String: Any], timeout: TimeInterval = RockTimeout.request) async throws -> RockHTTPResponse {
        guard let url = url(path) else { throw RockAPIError.invalidURL }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        return try await send(request)
    }

    func send(_ request: URLRequest) async throws -> RockHTTPResponse {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw RockAPIError.malformed }
        return RockHTTPResponse(status: http.statusCode, data: data, headers: http.allHeaderFields)
    }

    func previewMeta() async throws -> PreviewMeta {
        let response = try await get("api/preview-meta")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        let assets = json["assets"] as? [String: Any]
        let l0 = RockJSON.int64(json["L0_lifetime"]) ?? RockGrid.defaultL0
        return PreviewMeta(
            ok: RockJSON.bool(json["ok"]) ?? false,
            strikesEnabled: RockJSON.bool(json["strikes_enabled"]) ?? false,
            l0: l0,
            lifeRemaining: RockJSON.int64(json["life_remaining"]),
            stateVersion: RockJSON.int64(json["staging_state_version"]),
            pollMs: RockJSON.int(json["poll_ms"]) ?? 0,
            colorAsset: assets?["color"] as? String,
            normalAsset: assets?["normal"] as? String,
            detailAsset: assets?["detail"] as? String
        )
    }

    func health() async throws -> (lifeRemaining: Int64?, l0: Int64?, stateVersion: Int64?, tools: [Int]) {
        let response = try await get("api/staging/health")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        let tools = (json["tools"] as? [Any])?.compactMap { RockJSON.int($0) } ?? RockGrid.permittedTools
        return (
            RockJSON.int64(json["life_remaining"]),
            RockJSON.int64(json["L0"]),
            RockJSON.int64(json["state_version"]),
            tools
        )
    }

    func stone() async throws -> StoneSnapshot {
        let response = try await get("api/staging/stone")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        guard let remaining = RockJSON.int64(json["life_remaining"]),
              let version = RockJSON.int64(json["state_version"]) else {
            throw RockAPIError.malformed
        }
        return StoneSnapshot(
            lifeRemaining: remaining,
            lifeSpent: RockJSON.int64(json["life_spent"]),
            l0: RockJSON.int64(json["L0"]) ?? RockGrid.defaultL0,
            stateVersion: version,
            completed: RockJSON.bool(json["completed"]) ?? (remaining <= 0)
        )
    }

    func wall() async throws -> WallSnapshot {
        let response = try await get("api/staging/wall")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        guard RockJSON.bool(json["ok"]) ?? false else {
            throw RockAPIError.malformed
        }
        let rawEntries = json["entries"] as? [Any] ?? []
        var entries: [WallEntry] = []
        entries.reserveCapacity(rawEntries.count)
        for item in rawEntries {
            guard let dict = item as? [String: Any],
                  let publicId = dict["public_id"] as? String else { continue }
            let trimmed = publicId.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            entries.append(
                WallEntry(
                    publicId: trimmed,
                    strikeCount: RockJSON.int(dict["strike_count"]) ?? 0,
                    dentCount: RockJSON.int(dict["dent_count"]) ?? 0,
                    lastContributionAt: dict["last_contribution_at"] as? String ?? ""
                )
            )
        }
        return WallSnapshot(
            ok: true,
            limit: RockJSON.int(json["limit"]) ?? 50,
            contributorCount: RockJSON.int(json["contributor_count"]) ?? entries.count,
            unattributedStrikes: RockJSON.int(json["unattributed_strikes"]) ?? 0,
            entries: entries
        )
    }

    func marks() async throws -> MarksSnapshot {
        let response = try await get("api/staging/marks")
        guard (200...299).contains(response.status) else {
            throw RockAPIError.httpStatus(response.status)
        }
        if let json = RockJSON.object(response.data), let marks = RockJSON.marks(json["marks"]) {
            return MarksSnapshot(marks: marks)
        }
        if let array = try? JSONSerialization.jsonObject(with: response.data),
           let marks = RockJSON.marks(array) {
            return MarksSnapshot(marks: marks)
        }
        throw RockAPIError.malformed
    }

    func volumeMeta() async throws -> VolumeMeta {
        let response = try await get("mesh/volume_meta.json")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        guard let gridL = RockJSON.int(json["grid_l"]),
              let origin = RockJSON.doubles(json["origin"]), origin.count == 3,
              let span = RockJSON.doubles(json["span"]), span.count == 3 else {
            throw RockAPIError.malformed
        }
        return VolumeMeta(
            gridL: gridL,
            origin: origin,
            span: span,
            isoLevel: RockJSON.double(json["iso_level"]) ?? RockGrid.defaultISO
        )
    }

    func liveDensity() async throws -> DensityVolume {
        let response = try await get("api/staging/density", timeout: RockTimeout.resource)
        guard response.status == 200 else { throw RockAPIError.httpStatus(response.status) }
        let gridL = response.intHeader("X-Dent-Grid-L") ?? RockGrid.densityL
        let expected = gridL * gridL * gridL
        guard let values = DensityCodec.floats(from: response.data, expectedCount: expected) else {
            throw RockAPIError.malformed
        }
        guard let version = response.int64Header("X-Dent-State-Version"),
              let epoch = response.header("X-Dent-Epoch"), !epoch.isEmpty else {
            throw RockAPIError.malformed
        }
        return DensityVolume(
            values: values,
            version: version,
            epoch: epoch,
            lifeRemaining: response.int64Header("X-Dent-Life-Remaining"),
            gridL: gridL
        )
    }

    func staticDensity(filename: String = "dent_density_f32.bin", sha256: String? = nil) async throws -> [Float] {
        var query: [URLQueryItem] = []
        if let sha256, sha256.count >= 12 {
            query.append(URLQueryItem(name: "v", value: String(sha256.prefix(12))))
        }
        let response = try await get("mesh/\(filename)", query: query, timeout: RockTimeout.resource)
        guard response.status == 200, let values = DensityCodec.floats(from: response.data) else {
            throw RockAPIError.malformed
        }
        return values
    }

    func delta(since: Int64, epoch: String) async throws -> RockHTTPResponse {
        try await get(
            "api/staging/delta",
            query: [
                URLQueryItem(name: "since", value: String(since)),
                URLQueryItem(name: "epoch", value: epoch),
            ]
        )
    }

    func strikeAim(_ pending: PendingStrike) async throws -> RockHTTPResponse {
        var body: [String: Any] = [
            "u": pending.aim.u,
            "v": pending.aim.v,
            "w": pending.aim.w,
            "tool_k": pending.aim.toolK,
            "client_strike_uuid": pending.id.uuidString.lowercased(),
        ]
        if pending.aim.hasPairedWorldRay {
            body["origin_world"] = pending.aim.originWorld
            body["dir_world"] = pending.aim.dirWorld
        }
        let contributor = pending.contributorId.isEmpty ? DeviceID.load() : pending.contributorId
        body["contributor_id"] = contributor.lowercased()
        return try await postJSON("api/staging/strike_aim", body: body)
    }

    static func decodeStrike(_ data: Data) -> StrikeAimResponse? {
        guard let json = RockJSON.object(data) else { return nil }
        // A 2xx body without `applied` is not a durable strike result; keep the queued UUID.
        guard json["applied"] != nil else { return nil }
        let after = json["after"] as? [String: Any]
        return StrikeAimResponse(
            ok: RockJSON.bool(json["ok"]) ?? false,
            applied: RockJSON.bool(json["applied"]) ?? false,
            idempotentReplay: RockJSON.bool(json["idempotent_replay"]) ?? false,
            reason: json["reason"] as? String,
            lifeRemaining: RockJSON.int64(after?["life_remaining"]) ?? RockJSON.int64(json["life_remaining"]),
            lifeSpent: RockJSON.int64(after?["life_spent"]) ?? RockJSON.int64(json["life_spent"]),
            l0: RockJSON.int64(after?["L0"]) ?? RockJSON.int64(json["L0"]),
            stateVersion: RockJSON.int64(after?["state_version"]) ?? RockJSON.int64(json["next_state_version"]),
            completed: RockJSON.bool(after?["completed"]) ?? false,
            displayMarks: RockJSON.marks(json["display_marks"]),
            clientStrikeUUID: json["client_strike_uuid"] as? String
        )
    }

    func colorMeta() async throws -> ColorMeta {
        let response = try await get("mesh/color_meta.json")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        let gridL = RockJSON.int(json["grid_l"]) ?? RockGrid.colorL
        let bytes = RockJSON.int(json["byte_length"]) ?? (gridL * gridL * gridL * 4)
        return ColorMeta(gridL: gridL, byteLength: bytes)
    }

    func colorVolume(assetHash: String?, expectedBytes: Int = RockGrid.colorBytes) async throws -> Data {
        var query: [URLQueryItem] = []
        if let assetHash, !assetHash.isEmpty {
            query.append(URLQueryItem(name: "v", value: assetHash))
        }
        let response = try await get("mesh/dent_color_rgba8.bin", query: query, timeout: RockTimeout.resource)
        guard response.status == 200, response.data.count == expectedBytes else {
            throw RockAPIError.malformed
        }
        return response.data
    }

    func normalMeta() async throws -> NormalMeta {
        let response = try await get("mesh/normal_meta.json")
        guard (200...299).contains(response.status), let json = RockJSON.object(response.data) else {
            throw RockAPIError.httpStatus(response.status)
        }
        let gridL = RockJSON.int(json["grid_l"]) ?? RockGrid.normalL
        let bytes = RockJSON.int(json["byte_length"]) ?? (gridL * gridL * gridL * 4)
        return NormalMeta(gridL: gridL, byteLength: bytes)
    }

    func normalVolume(assetHash: String?, expectedBytes: Int = RockGrid.normalBytes) async throws -> Data {
        var query: [URLQueryItem] = []
        if let assetHash, !assetHash.isEmpty {
            query.append(URLQueryItem(name: "v", value: assetHash))
        }
        let response = try await get("mesh/dent_normal_rgba8.bin", query: query, timeout: RockTimeout.resource)
        guard response.status == 200, response.data.count == expectedBytes else {
            throw RockAPIError.malformed
        }
        if let assetHash, !assetHash.isEmpty {
            let digest = SHA256.hash(data: response.data).map { String(format: "%02x", $0) }.joined()
            guard digest.hasPrefix(assetHash.lowercased()) else {
                throw RockAPIError.malformed
            }
        }
        return response.data
    }

    func detailPNG(assetHash: String?) async throws -> Data {
        var query: [URLQueryItem] = []
        if let assetHash, !assetHash.isEmpty {
            query.append(URLQueryItem(name: "v", value: assetHash))
        }
        let response = try await get("mesh/detail.png", query: query, timeout: RockTimeout.resource)
        guard response.status == 200, !response.data.isEmpty else {
            throw RockAPIError.malformed
        }
        return response.data
    }
}
