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
    private let lock = NSLock()
    private var cached: [PendingStrike]?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func strikes() -> [PendingStrike] {
        lock.lock()
        defer { lock.unlock() }
        return loadLocked()
    }

    var count: Int { strikes().count }

    @discardableResult
    func append(_ strike: PendingStrike) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        var current = loadLocked()
        guard current.count < Self.capacity else { return false }
        current.append(strike)
        return persistLocked(current)
    }

    func removeAll(ids: [UUID]) {
        guard !ids.isEmpty else { return }
        lock.lock()
        defer { lock.unlock() }
        let removed = Set(ids)
        _ = persistLocked(loadLocked().filter { !removed.contains($0.id) })
    }

    var rejectedCount: Int {
        defaults.integer(forKey: rejectedKey)
    }

    func recordRejection() {
        defaults.set(rejectedCount + 1, forKey: rejectedKey)
    }

    private func loadLocked() -> [PendingStrike] {
        if let cached { return cached }
        guard let data = defaults.data(forKey: key),
              let decoded = try? JSONDecoder().decode([PendingStrike].self, from: data) else {
            cached = []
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
        cached = strikes
        if changed {
            _ = persistLocked(strikes)
        }
        return strikes
    }

    @discardableResult
    private func persistLocked(_ strikes: [PendingStrike]) -> Bool {
        guard let data = try? JSONEncoder().encode(strikes) else { return false }
        defaults.set(data, forKey: key)
        cached = strikes
        return true
    }
}
