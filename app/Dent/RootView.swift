import SwiftUI

struct RootView: View {
    @StateObject private var store = DentStore()

    var body: some View {
        TabView {
            StoneView()
                .environmentObject(store)
                .tabItem {
                    Label("Stone", systemImage: "cube.fill")
                }
            WallView()
                .environmentObject(store)
                .tabItem {
                    Label("Wall", systemImage: "text.bubble")
                }
        }
        .tint(.white)
        .task {
            await store.refresh()
            while !Task.isCancelled {
                let delay = max(store.pollMs, 1000)
                try? await Task.sleep(for: .milliseconds(delay))
                guard !Task.isCancelled else { break }
                await store.pollSharedRock()
            }
        }
    }
}

#Preview {
    RootView()
        .preferredColorScheme(.dark)
}
