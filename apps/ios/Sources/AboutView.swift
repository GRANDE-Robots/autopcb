// AboutView.swift
// Responsibility: the app's copyright, license and source code, and the toolbar
// button that opens them.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import SwiftUI

/// The toolbar button that opens the license.
struct AboutLink: View {
    var body: some View {
        NavigationLink {
            LicenseText()
                .navigationTitle("about")
                .navigationBarTitleDisplayMode(.inline)
        } label: {
            Label("about", systemImage: "info.circle")
        }
        .accessibilityIdentifier("aboutButton")
    }
}

/// Shows `about.txt` and, after it, the GPL from the repository's `LICENSE`, as text
/// that can be scrolled and selected.
struct LicenseText: UIViewRepresentable {
    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.isEditable = false
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.textColor = .label
        view.textContainerInset = UIEdgeInsets(top: 16, left: 12, bottom: 16, right: 12)
        view.accessibilityIdentifier = "aboutText"
        view.text = text("about.txt") + text("LICENSE")
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {}

    /// The text of a file in the app; empty when it is missing.
    private func text(_ name: String) -> String {
        let file = Bundle.main.bundleURL.appendingPathComponent(name)
        return (try? String(contentsOf: file, encoding: .utf8)) ?? ""
    }
}
