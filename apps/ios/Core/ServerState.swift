// ServerState.swift
// Responsibility: classify the result of the `/api/info` check into one of the
// states the app shows. Pure logic, no network access.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import Foundation

/// What the app learned about the server behind a pairing link.
enum ServerState: Equatable {
    /// The request failed or timed out.
    case unreachable
    /// A TLS server presented a certificate other than the paired one.
    case untrusted
    /// A server answered but is not an AutoPCB server speaking API level 1.
    case notAutoPCB
    /// An AutoPCB server answered and refused the token.
    case tokenRejected
    /// An AutoPCB server answered and accepted the token.
    case ready

    /// The Localizable.strings key of the message for this state; empty for `ready`.
    var messageKey: String {
        switch self {
        case .unreachable: return "status_unreachable"
        case .untrusted: return "status_untrusted"
        case .notAutoPCB: return "status_not_autopcb"
        case .tokenRejected: return "status_token_rejected"
        case .ready: return ""
        }
    }
}

/// Maps an `/api/info` response, or the error that replaced it, to a state.
struct InfoClassifier {
    /// The JSON fields of `/api/info` that the app reads.
    private struct Info: Decodable {
        let product: String?
        let api: Int?
        let authorized: Bool?
    }

    /// Classifies one `/api/info` attempt.
    ///
    /// Inputs: data, the response body, if any; error, the failure, if any.
    /// Outputs: `unreachable` for any error or missing body, `notAutoPCB` for a
    /// body that is not JSON or has product other than "AutoPCB" or api other
    /// than 1, `tokenRejected` for authorized false, otherwise `ready`.
    func callAsFunction(data: Data?, error: Error?) -> ServerState {
        guard error == nil, let data = data else { return .unreachable }
        guard let info = try? JSONDecoder().decode(Info.self, from: data),
            info.product == "AutoPCB", info.api == 1
        else { return .notAutoPCB }
        return info.authorized == true ? .ready : .tokenRejected
    }
}
