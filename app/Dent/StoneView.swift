import SwiftUI

struct StoneView: View {
    @EnvironmentObject private var store: DentStore
    @State private var pulse = false

    var body: some View {
        GeometryReader { geo in
            let stoneSize = min(geo.size.width * 0.94, geo.size.height * 0.48)

            ZStack {
                Color.black.ignoresSafeArea()

                VStack(spacing: 14) {
                    ProgressHeader()
                        .padding(.top, 16)
                        .accessibilityElement(children: .combine)

                    Stone3DView()
                        .frame(width: stoneSize, height: stoneSize)
                        .opacity(pulse ? 1 : 0)
                        .accessibilityElement(children: .contain)

                    ToolRow()

                    VStack(spacing: 8) {
                        Text("Drag to rotate. Tap the visible rock to strike.")
                            .font(.caption)
                            .foregroundColor(.gray)

                        if store.stoneComplete {
                            Text("The stone is complete. Every dent is in place.")
                                .font(.caption2)
                                .foregroundColor(.white.opacity(0.7))
                        } else if !store.reachable {
                            Text("Offline - strikes queue up and send later")
                                .font(.caption2)
                                .foregroundColor(.orange.opacity(0.8))
                        } else if store.queueIsFull {
                            Text("Too many queued strikes - you can strike again once the queue clears")
                                .font(.caption2)
                                .foregroundColor(.orange.opacity(0.8))
                        } else if let rejection = store.rejection {
                            Text(rejection)
                                .font(.caption2)
                                .foregroundColor(.orange.opacity(0.8))
                        } else if store.coolingDown {
                            Text("Server is busy - queued strikes retry shortly")
                                .font(.caption2)
                                .foregroundColor(.gray)
                        } else if store.pendingCount > 0 {
                            Text("\(store.pendingCount) queued strikes sending...")
                                .font(.caption2)
                                .foregroundColor(.gray)
                        } else if let status = RockClientBridge.strikeStatus(store) {
                            Text(status)
                                .font(.caption2)
                                .foregroundColor(.gray)
                        }
                    }

                    Text("Begun before you arrived. Ending long after you're gone.")
                        .font(.caption2)
                        .foregroundColor(.gray)
                        .padding(.bottom, 24)
                }
            }
        }
        .onAppear {
            withAnimation(.easeIn(duration: 0.6)) { pulse = true }
            Task { await RockClientBridge.syncDensity(store) }
        }
    }
}

struct ToolRow: View {
    @EnvironmentObject private var store: DentStore
    @ObservedObject private var session = RockSessionState.shared

    private let tools: [(name: String, k: Int)] = [
        ("Chisel", 1),
        ("Hammer", 100),
        ("Drill", 1000),
    ]

    var body: some View {
        HStack(spacing: 10) {
            ForEach(tools, id: \.k) { tool in
                let selected = session.selectedToolK == tool.k
                Button {
                    session.setTool(tool.k)
                    RockClientBridge.setTool(store, tool.k)
                } label: {
                    Text("\(tool.name) · \(tool.k)")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundColor(selected ? .black : .white)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(selected ? Color.white : Color(white: 0.16))
                        .clipShape(Capsule())
                }
                .accessibilityLabel("\(tool.name), strength \(tool.k)")
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Strike tools")
    }
}

struct ProgressHeader: View {
    @EnvironmentObject private var store: DentStore

    var body: some View {
        let remaining = RockClientBridge.lifeRemaining(store)
        let cap = max(RockClientBridge.l0(store), 1)
        VStack(spacing: 6) {
            Text(human(remaining))
                .font(.system(size: 34, weight: .bold, design: .monospaced))
                .contentTransition(.numericText())
                .animation(.easeOut(duration: 0.25), value: remaining)
                .accessibilityLabel("Life remaining: \(human(remaining)) of \(human(cap))")

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(white: 0.18))
                    Capsule()
                        .fill(LinearGradient(colors: [.white.opacity(0.9), .gray], startPoint: .leading, endPoint: .trailing))
                        .frame(width: max(6, geo.size.width * CGFloat(remaining) / CGFloat(cap)))
                }
            }
            .frame(height: 6)
            .padding(.horizontal, 40)
            .accessibilityHidden(true)

            Text("\(human(remaining)) life remaining of \(human(cap))")
                .font(.caption)
                .foregroundColor(.gray)
        }
    }

    private func human(_ value: Int64) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        return formatter.string(from: NSNumber(value: value)) ?? "\(value)"
    }
}
