import Foundation

struct PendingStrike: Codable, Identifiable, Equatable {
    let id: UUID
    let aim: StrikeAim

    init(id: UUID = UUID(), aim: StrikeAim) {
        self.id = id
        self.aim = aim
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
              let strikes = try? JSONDecoder().decode([PendingStrike].self, from: data) else {
            return []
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
