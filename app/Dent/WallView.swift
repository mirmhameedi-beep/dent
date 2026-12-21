import SwiftUI

struct WallView: View {
    @EnvironmentObject private var store: DentStore

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            VStack(alignment: .leading, spacing: 16) {
                Text("Wall")
                    .font(.system(.largeTitle, design: .serif))
                    .foregroundColor(.white)
                    .frame(maxWidth: .infinity, alignment: .center)
                    .padding(.top, 24)

                if let wall = store.wall {
                    Text(contributorLabel(wall.contributorCount))
                        .font(.system(.caption, design: .monospaced))
                        .foregroundColor(.gray)
                        .frame(maxWidth: .infinity, alignment: .center)

                    if wall.unattributedStrikes > 0 {
                        Text(unattributedLabel(wall.unattributedStrikes))
                            .font(.system(.caption, design: .monospaced))
                            .foregroundColor(Color(white: 0.62))
                            .multilineTextAlignment(.center)
                            .frame(maxWidth: .infinity)
                            .padding(.horizontal, 20)
                    }

                    if wall.entries.isEmpty {
                        Text("No attributed contributions yet.")
                            .font(.system(.body, design: .monospaced))
                            .foregroundColor(Color(white: 0.45))
                            .frame(maxWidth: .infinity, alignment: .center)
                            .padding(.top, 24)
                    } else {
                        ScrollView {
                            LazyVStack(alignment: .leading, spacing: 10) {
                                ForEach(wall.entries) { entry in
                                    WallRow(entry: entry)
                                }
                            }
                            .padding(.horizontal, 20)
                            .padding(.bottom, 24)
                        }
                    }
                } else if let error = store.wallError {
                    Text(error)
                        .font(.system(.body, design: .monospaced))
                        .foregroundColor(.gray)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: .infinity)
                        .padding(.horizontal, 28)
                        .padding(.top, 24)
                } else {
                    Text("Loading Wall…")
                        .font(.system(.body, design: .monospaced))
                        .foregroundColor(.gray)
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.top, 24)
                }

                Spacer(minLength: 0)
            }
        }
        .task {
            await store.loadWall()
        }
    }

    private func contributorLabel(_ count: Int) -> String {
        count == 1 ? "1 contributor" : "\(count) contributors"
    }

    private func unattributedLabel(_ count: Int) -> String {
        count == 1
            ? "1 earlier dent has no contributor identity."
            : "\(count) earlier dents have no contributor identity."
    }
}

private struct WallRow: View {
    let entry: WallEntry

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(entry.publicId)
                .font(.system(.body, design: .monospaced))
                .foregroundColor(.white)
            Text("\(entry.strikeCount) \(entry.strikeCount == 1 ? "strike" : "strikes") · \(entry.dentCount) \(entry.dentCount == 1 ? "dent" : "dents")")
                .font(.system(.caption, design: .monospaced))
                .foregroundColor(.gray)
            if !entry.lastContributionAt.isEmpty {
                Text(entry.lastContributionAt)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundColor(Color(white: 0.4))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
        .padding(.horizontal, 12)
        .background(Color(white: 0.08))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Contributor \(entry.publicId), \(entry.dentCount) dents")
    }
}

#Preview {
    WallView()
        .environmentObject(DentStore())
        .preferredColorScheme(.dark)
}
