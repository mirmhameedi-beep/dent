import Foundation
import Security

enum DeviceID {
    private static let service = "com.dent.app"
    private static let account = "device-id"
    private static let lock = NSLock()
    private static var cached: String?

    static func load() -> String {
        lock.lock()
        defer { lock.unlock() }
        if let cached, !cached.isEmpty {
            return cached
        }
        if let existing = read(), !existing.isEmpty {
            cached = existing
            return existing
        }
        let generated = UUID().uuidString.lowercased()
        save(generated)
        cached = generated
        return generated
    }

    private static func read() -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data,
              let value = String(data: data, encoding: .utf8) else {
            return nil
        }
        return value
    }

    private static func save(_ value: String) {
        let base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account
        ]
        let data = Data(value.utf8)
        let updated = SecItemUpdate(base as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if updated == errSecSuccess {
            return
        }
        var add = base
        add[kSecValueData as String] = data
        SecItemAdd(add as CFDictionary, nil)
    }
}
