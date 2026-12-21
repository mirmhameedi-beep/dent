import Foundation

struct PendingStrike: Codable, Identifiable, Equatable {
    let id: UUID
    let aim: StrikeAim
    /// Frozen at enqueue so a later launch resends the same contributor for this strike.
    let contributorId: String

    enum CodingKeys: String, CodingKey {
        case id, aim
        case contributorId = "contributor_id"
    }

    init(id: UUID = UUID(), aim: StrikeAim, contributorId: String = DeviceID.load()) {
        self.id = id
        self.aim = aim
        self.contributorId = contributorId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(UUID.self, forKey: .id)
        aim = try container.decode(StrikeAim.self, forKey: .aim)
        let decoded = try container.decodeIfPresent(String.self, forKey: .contributorId) ?? ""
        contributorId = decoded.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(id, forKey: .id)
        try container.encode(aim, forKey: .aim)
        try container.encode(contributorId, forKey: .contributorId)
    }
}

final class PendingStrikeStore: @unchecked Sendable {
    static let capacity = 2_000
    private let defaults: UserDefaults
    private let key = "dent.pendingStrikes"
    private let rejectedKey = "dent.rejectedStrikes"

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func strikes() -> [PendingStrike] {
        guard let data = defaults.data(forKey: key),
              let decoded = try? JSONDecoder().decode([PendingStrike].self, from: data) else {
            return []
        }
        var changed = false
        let strikes = decoded.map { strike -> PendingStrike in
            guard strike.contributorId.isEmpty else { return strike }
            // Legacy queued rows had no contributor_id. Bind the surviving Keychain
            // DeviceID once and persist it so a later launch cannot mint another.
            changed = true
            return PendingStrike(id: strike.id, aim: strike.aim, contributorId: DeviceID.load())
        }
        if changed, let rewritten = try? JSONEncoder().encode(strikes) {
            defaults.set(rewritten, forKey: key)
        }
        return strikes
    }

    var count: Int { strikes().count }

    @discardableResult
    func append(_ strike: PendingStrike) -> Bool {
        var current = strikes()
        guard current.count < Self.capacity else { return false }
        current.append(strike)
        guard let data = try? JSONEncoder().encode(current) else { return false }
        defaults.set(data, forKey: key)
        return true
    }

    func removeAll(ids: [UUID]) {
        guard !ids.isEmpty else { return }
        let removed = Set(ids)
        if let data = try? JSONEncoder().encode(strikes().filter { !removed.contains($0.id) }) {
            defaults.set(data, forKey: key)
        }
    }

    var rejectedCount: Int {
        defaults.integer(forKey: rejectedKey)
    }

    func recordRejection() {
        defaults.set(rejectedCount + 1, forKey: rejectedKey)
    }
}
