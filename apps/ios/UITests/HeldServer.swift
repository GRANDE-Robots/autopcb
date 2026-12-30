// HeldServer.swift
// Responsibility: a server inside a UI test that accepts any token and answers
// `/api/info` only when the test says so; every other request is refused.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import Foundation
import Network

/// Speaks just enough HTTP on 127.0.0.1 to be paired with.
final class HeldServer: @unchecked Sendable {
    private static let info =
        #"{"product":"AutoPCB","version":"1.0","api":1,"authorized":true}"#
    private let listener: NWListener
    private let queue = DispatchQueue(label: "HeldServer")
    private var waiting: [NWConnection] = []
    private var isHolding: Bool
    private var paths: [String] = []

    /// Starts to listen on a free port.
    ///
    /// Inputs: holding, true when answers wait for `answer()`.
    init(holding: Bool) throws {
        isHolding = holding
        listener = try NWListener(using: .tcp, on: .any)
        listener.newConnectionHandler = { [weak self] in self?.accept($0) }
        let ready = DispatchSemaphore(value: 0)
        listener.stateUpdateHandler = { if case .ready = $0 { ready.signal() } }
        listener.start(queue: queue)
        _ = ready.wait(timeout: .now() + 10)
    }

    /// The link that pairs with this server.
    var link: String { "http://127.0.0.1:\(listener.port?.rawValue ?? 0)/#token=x" }

    /// The paths asked for so far.
    var asked: [String] { queue.sync { paths } }

    /// Sends the answers that were held back, and holds back no more.
    func answer() {
        queue.sync {
            isHolding = false
            waiting.forEach(send)
            waiting = []
        }
    }

    /// Reads one request of a new connection.
    private func accept(_ connection: NWConnection) {
        connection.start(queue: queue)
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, _, _ in
            let words = String(decoding: data ?? Data(), as: UTF8.self).split(separator: " ")
            let path = words.count > 1 ? String(words[1]) : ""
            self.paths.append(path)
            if path != "/api/info" {
                connection.cancel()
            } else if self.isHolding {
                self.waiting.append(connection)
            } else {
                self.send(connection)
            }
        }
    }

    /// Sends the answer of an AutoPCB server and closes the connection.
    private func send(_ connection: NWConnection) {
        let head = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + "Content-Length: \(Self.info.utf8.count)\r\nConnection: close\r\n\r\n"
        connection.send(
            content: Data((head + Self.info).utf8),
            completion: .contentProcessed { _ in connection.cancel() })
    }
}
