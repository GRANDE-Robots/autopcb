// PairView.swift
// Responsibility: the pair screen: scan the QR code or paste the link, then
// pair and show the result message; its toolbar opens the license.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import SwiftUI

/// Collects a pairing link and starts pairing.
struct PairView: View {
    @EnvironmentObject private var model: AppModel
    @State private var linkText = ""
    @State private var isScanning = false

    var body: some View {
        VStack(spacing: 16) {
            Text("pair_title")
                .font(.title2).bold()
            Text("pair_intro")
                .multilineTextAlignment(.center)
            Button("scan_button") { isScanning = true }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("scanButton")
            TextField("link_field", text: $linkText)
                .textFieldStyle(.roundedBorder)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .keyboardType(.URL)
                .accessibilityIdentifier("linkField")
            Button("pair_button") { Task { await model.pair(from: linkText) } }
                .buttonStyle(.bordered)
                .disabled(model.isBusy)
                .accessibilityIdentifier("pairButton")
            if model.isBusy {
                ProgressView()
            }
            if let message = model.message {
                Text(message)
                    .foregroundStyle(.red)
                    .multilineTextAlignment(.center)
                    .accessibilityIdentifier("pairMessage")
            }
        }
        .padding()
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                AboutLink()
            }
        }
        .sheet(isPresented: $isScanning) {
            ScannerView(
                onCode: { code in
                    isScanning = false
                    linkText = code
                    Task { await model.pair(from: code) }
                },
                onUnavailable: {
                    isScanning = false
                    model.message = String(localized: "camera_unavailable")
                })
        }
    }
}
