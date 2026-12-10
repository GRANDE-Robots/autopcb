// ServerProbe.swift
// Responsibility: ask `/api/info` of a paired server with the bearer token, over
// TLS only to the pinned certificate, and return the classified state. The only network call the app makes itself.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import Foundation

/// Calls `GET /api/info` and classifies the answer.
struct ServerProbe {
    /// Seconds to wait before treating the server as unreachable.
    static let timeoutSeconds: TimeInterval = 5

    /// Checks one server.
    ///
    /// Inputs: link, the origin, token and, over TLS, certificate pin to check.
    /// Outputs: the classified state; a refused certificate is `untrusted` and every
    /// other failure, including a timeout, is `unreachable`. The token is sent only
    /// in the Authorization header.
    func callAsFunction(_ link: PairingLink) async -> ServerState {
        var request = URLRequest(
            url: link.origin.url.appendingPathComponent("api/info"),
            timeoutInterval: Self.timeoutSeconds)
        request.setValue("Bearer \(link.token)", forHTTPHeaderField: "Authorization")
        let check = TrustCheck(link: link)
        let session = URLSession(configuration: .ephemeral, delegate: check, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        do {
            let (data, _) = try await session.data(for: request)
            return InfoClassifier()(data: data, error: nil)
        } catch {
            return check.refused ? .untrusted : InfoClassifier()(data: nil, error: error)
        }
    }
}

/// Session delegate that applies a pairing's certificate pin and remembers a refusal.
final class TrustCheck: NSObject, URLSessionDelegate {
    private let link: PairingLink
    /// True once the server presented a certificate the pin refused.
    private(set) var refused = false

    init(link: PairingLink) {
        self.link = link
    }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge)
        async -> (URLSession.AuthChallengeDisposition, URLCredential?)
    {
        let answer = link.answer(challenge)
        if answer.0 == .cancelAuthenticationChallenge { refused = true }
        return answer
    }
}
