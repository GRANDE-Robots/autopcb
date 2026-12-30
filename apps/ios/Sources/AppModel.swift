// AppModel.swift
// Responsibility: app state shared by the screens: the stored pairing, the
// pairing attempt, and the connection state shown over the web view.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import Foundation
import UIKit

/// How the paired computer looks from the phone.
enum Connection: Equatable {
    /// The server answered and accepted the token.
    case online
    /// The server cannot be used; the text says why.
    case lost(String)
    /// The server refused the stored token.
    case rejected

    /// The text that covers the page, or nil when the page shows.
    var message: String? {
        switch self {
        case .online: nil
        case .lost(let text): text
        case .rejected: ServerState.tokenRejected.message
        }
    }
}

extension ServerState {
    /// The message shown to the user for this state, in the app's language.
    var message: String {
        String(localized: String.LocalizationValue(messageKey))
    }
}

/// Holds the pairing and connection state and performs pairing.
@MainActor
final class AppModel: ObservableObject {
    /// The stored pairing, or nil when the pair screen should show.
    @Published private(set) var pairing: PairingLink?
    /// True while the pair screen shows although a pairing is stored.
    @Published private(set) var isPairingAgain = false
    /// The connection state of the paired computer.
    @Published private(set) var connection: Connection = .online {
        didSet { announce(connection.message) }
    }
    /// Incremented whenever the web view must load the page again.
    @Published private(set) var reloadCount = 0
    /// The message shown on the pair screen, if any.
    @Published var message: String? {
        didSet { announce(message) }
    }
    /// True while a pairing attempt is waiting for the server.
    @Published private(set) var isBusy = false

    private let store = PairingStore()
    private let probe = ServerProbe()
    /// Counts the pairing attempts, so that one the person left changes nothing.
    private var attempt = 0

    /// Loads the stored pairing, if any.
    init() {
        pairing = store.load()
    }

    /// Pairs from link text and stores the pairing only when the server is ready.
    ///
    /// Inputs: text, a pasted or scanned pairing link.
    /// Outputs: sets `pairing` on success, otherwise sets `message`; neither when the
    /// person left the attempt or began another one before the server answered.
    func pair(from text: String) async {
        guard let link = LinkParser()(text) else {
            message = String(localized: "status_bad_link")
            return
        }
        attempt += 1
        let current = attempt
        isBusy = true
        let state = await probe(link)
        guard current == attempt else { return }
        isBusy = false
        guard state == .ready else {
            message = state.message
            return
        }
        guard store.save(link) else {
            message = String(localized: "keychain_failed")
            return
        }
        message = nil
        connection = .online
        pairing = link
        isPairingAgain = false
    }

    /// Opens the pair screen, or closes it again. The stored pairing stays until a new
    /// link is accepted. An attempt that still waits for its server is left.
    func pairAgain(_ isOpen: Bool) {
        attempt += 1
        isBusy = false
        message = nil
        isPairingAgain = isOpen
    }

    /// Checks the paired server again and updates the connection state.
    ///
    /// Outputs: a transition to online makes the web view reload. A message that covers
    /// the page tells that the check runs.
    func recheck() async {
        guard let link = pairing, !isPairingAgain else { return }
        if connection != .online {
            connection = .lost(String(localized: "status_checking"))
        }
        let state = await probe(link)
        switch state {
        case .ready:
            if connection != .online {
                connection = .online
                reloadCount += 1
            }
        case .tokenRejected:
            connection = .rejected
        case .unreachable, .untrusted, .notAutoPCB:
            connection = .lost(state.message)
        }
    }

    /// Records that the web view could not load the page.
    func markConnectionLost() {
        connection = .lost(ServerState.unreachable.message)
    }

    /// Clears the Keychain and returns to the pair screen.
    func forget() {
        store.clear()
        pairing = nil
        message = nil
    }

    /// Reads a message to a person who uses VoiceOver.
    private func announce(_ text: String?) {
        guard let text else { return }
        UIAccessibility.post(notification: .announcement, argument: text)
    }
}
