// CertificatePin.swift
// Responsibility: trust only the server certificate whose SHA-256 the pairing link
// carries, and answer TLS challenges for one pairing.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import CryptoKit
import Foundation
import Security

/// The SHA-256 fingerprint of the one certificate a paired TLS server may present.
///
/// `autopcb serve` signs its own certificate, so no authority vouches for it; the
/// fingerprint in the pairing link does instead.
struct CertificatePin: Codable, Equatable {
    /// The fingerprint as 64 lower-case hex digits.
    let hex: String

    /// Reads a fingerprint.
    ///
    /// Inputs: text, hex digits in either case.
    /// Outputs: nil unless the text is exactly 64 hex digits.
    init?(_ text: String) {
        let lower = text.lowercased()
        guard lower.count == 64, lower.allSatisfy({ "0123456789abcdef".contains($0) })
        else { return nil }
        hex = lower
    }

    /// Says whether a certificate's DER bytes have this fingerprint.
    func matches(_ der: Data) -> Bool {
        SHA256.hash(data: der).map { String(format: "%02x", $0) }.joined() == hex
    }

    /// Says whether the first certificate the server presented has this fingerprint.
    func trusts(_ trust: SecTrust) -> Bool {
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
            let leaf = chain.first
        else { return false }
        return matches(SecCertificateCopyData(leaf) as Data)
    }
}

extension PairingLink {
    /// Answers an authentication challenge for this pairing.
    ///
    /// Inputs: challenge, from a URL session or web view.
    /// Outputs: default handling for anything but a server-trust challenge; the
    /// server's own credential when it is the paired host and port and presents the
    /// pinned certificate; otherwise a cancellation.
    func answer(_ challenge: URLAuthenticationChallenge)
        -> (URLSession.AuthChallengeDisposition, URLCredential?)
    {
        let space = challenge.protectionSpace
        guard space.authenticationMethod == NSURLAuthenticationMethodServerTrust else {
            return (.performDefaultHandling, nil)
        }
        guard let trust = space.serverTrust, let pin = pin,
            space.host.lowercased() == origin.host, space.port == origin.port,
            pin.trusts(trust)
        else { return (.cancelAuthenticationChallenge, nil) }
        return (.useCredential, URLCredential(trust: trust))
    }
}
