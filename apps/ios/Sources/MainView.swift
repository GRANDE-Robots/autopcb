// MainView.swift
// Responsibility: the main screen: the web view, the connection overlays,
// the button that opens the license and the Forget this computer button, which asks.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import SwiftUI

/// Shows the paired computer's page with state overlays.
struct MainView: View {
    @EnvironmentObject private var model: AppModel
    @State private var isAskingToForget = false
    /// The pairing being shown.
    let link: PairingLink

    var body: some View {
        NavigationStack {
            WebView(
                link: link, reloadCount: model.reloadCount,
                onFailure: { model.markConnectionLost() }
            )
            .overlay {
                if let text = model.connection.message {
                    card(text, retry: model.connection != .rejected)
                }
            }
            .navigationTitle("AutoPCB")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    AboutLink()
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("forget", role: .destructive) { isAskingToForget = true }
                }
            }
            .alert("forget", isPresented: $isAskingToForget) {
                Button("forget", role: .destructive) { model.forget() }
                Button("cancel", role: .cancel) {}
            } message: {
                Text("forget_warning")
            }
        }
    }

    /// A plain message over the page, with Pair again and an optional Retry. It scrolls
    /// when the text is too large for the screen.
    private func card(_ text: String, retry: Bool) -> some View {
        ViewThatFits(in: .vertical) {
            content(text, retry: retry)
            ScrollView { content(text, retry: retry) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.background)
    }

    /// The text and the buttons of the card.
    private func content(_ text: String, retry: Bool) -> some View {
        VStack(spacing: 12) {
            Text(text).multilineTextAlignment(.center)
            if retry {
                Button("retry") { Task { await model.recheck() } }
                    .buttonStyle(.borderedProminent)
            }
            Button("pair_again") { model.pairAgain(true) }
                .buttonStyle(.bordered)
        }
        .padding()
        .frame(maxWidth: .infinity)
    }
}
