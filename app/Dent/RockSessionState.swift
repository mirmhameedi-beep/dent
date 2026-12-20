import Foundation

/// Local tool choice while the compile-time store adapter cannot persist `selectedToolK`.
/// Parent integration: read/write `store.selectedToolK` / `store.setTool` instead.
@MainActor
final class RockSessionState: ObservableObject {
    static let shared = RockSessionState()
    @Published var selectedToolK: Int = 1

    func setTool(_ toolK: Int) {
        selectedToolK = (toolK == 100 || toolK == 1000) ? toolK : 1
    }
}
