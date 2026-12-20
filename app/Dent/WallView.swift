import SwiftUI

struct WallView: View {
    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            VStack(spacing: 12) {
                Text("The shared Wall is not on this host yet.")
                    .font(.system(.title3, design: .monospaced))
                    .foregroundColor(.gray)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 28)
                Text("Contributor names will appear here when the Wall is served.")
                    .font(.system(.caption, design: .monospaced))
                    .foregroundColor(Color(white: 0.4))
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 28)
            }
            .accessibilityElement(children: .combine)
        }
    }
}

#Preview {
    WallView()
        .preferredColorScheme(.dark)
}
