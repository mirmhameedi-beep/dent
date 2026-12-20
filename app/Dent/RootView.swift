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
                .tabItem {
                    Label("Wall", systemImage: "text.bubble")
                }
        }
        .tint(.white)
        .task {
            await store.refresh()
            await RockClientBridge.syncDensity(store)
        }
    }
}

#Preview {
    RootView()
        .preferredColorScheme(.dark)
}
