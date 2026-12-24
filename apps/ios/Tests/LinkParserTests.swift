// LinkParserTests.swift
// Responsibility: unit tests for the pairing link parser and origin matching.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

/// Checks of what the parser reads from a pairing link and which URLs match its origin.
final class LinkParserTests: XCTestCase {
    private let pin = "df4c0c347bd9e1e47e797307db1e87dd635b2e6b42fbccb1dfda7ffaab8b155e"

    func testValidLinkGivesOriginAndToken() {
        let link = LinkParser()("http://192.168.1.5:8765/#token=abc123")
        XCTAssertEqual(link?.origin, Origin(scheme: "http", host: "192.168.1.5", port: 8765))
        XCTAssertEqual(link?.token, "abc123")
    }

    func testMissingTokenIsRejected() {
        XCTAssertNil(LinkParser()("http://192.168.1.5:8765/"))
        XCTAssertNil(LinkParser()("http://192.168.1.5:8765/#"))
        XCTAssertNil(LinkParser()("http://192.168.1.5:8765/#token="))
    }

    func testMissingPortDefaultsTo80() {
        XCTAssertEqual(LinkParser()("http://example.test/#token=t")?.origin.port, 80)
    }

    func testWrongSchemeIsRejected() {
        XCTAssertNil(LinkParser()("ftp://192.168.1.5:8765/#token=abc"))
        XCTAssertNil(LinkParser()("192.168.1.5:8765/#token=abc"))
    }

    func testTrailingWhitespaceAndExtraParametersAreIgnored() {
        let link = LinkParser()("  http://h.test:9/#token=abc&other=1\n")
        XCTAssertEqual(link?.token, "abc")
        XCTAssertEqual(link?.origin.port, 9)
    }

    func testLoginURLCarriesTokenAndLanguageInFragmentOnly() {
        let link = LinkParser()("http://h.test:9/#token=abc")
        XCTAssertEqual(
            link?.loginURL(language: "hi").absoluteString, "http://h.test:9/#token=abc&lang=hi")
    }

    func testHttpsLinkCarriesTheCertificatePin() {
        let link = LinkParser()("https://pc.tail.ts.net:8765/#token=abc&pin=\(pin.uppercased())")
        XCTAssertEqual(link?.origin, Origin(scheme: "https", host: "pc.tail.ts.net", port: 8765))
        XCTAssertEqual(link?.pin?.hex, pin)
        XCTAssertEqual(LinkParser()("https://h.test/#pin=\(pin)&token=t")?.origin.port, 443)
    }

    func testHttpsNeedsAPinAndHttpTakesNone() {
        XCTAssertNil(LinkParser()("https://h.test:9/#token=abc"))
        XCTAssertNil(LinkParser()("https://h.test:9/#token=abc&pin=1234"))
        XCTAssertNil(LinkParser()("https://h.test:9/#token=abc&pin=\(String(repeating: "g", count: 64))"))
        XCTAssertNil(LinkParser()("http://h.test:9/#token=abc&pin=\(pin)"))
        XCTAssertNil(LinkParser()("http://h.test:9/#token=abc")?.pin)
    }

    func testPinMatchesOnlyTheSha256OfTheBytes() {
        let abc = CertificatePin("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        XCTAssertEqual(abc?.matches(Data("abc".utf8)), true)
        XCTAssertEqual(abc?.matches(Data("abd".utf8)), false)
        XCTAssertNil(CertificatePin(String(pin.dropFirst())))
    }

    func testStoredLinkWithoutAPinStillDecodes() throws {
        let json = #"{"origin":{"scheme":"http","host":"h.test","port":9},"token":"t"}"#
        let link = try JSONDecoder().decode(PairingLink.self, from: Data(json.utf8))
        XCTAssertNil(link.pin)
        XCTAssertEqual(link.token, "t")
    }

    func testOriginMatchesOnlySameSchemeHostAndPort() {
        let origin = Origin(scheme: "http", host: "h.test", port: 9)
        XCTAssertTrue(origin.matches(URL(string: "http://h.test:9/api/jobs")!))
        XCTAssertTrue(origin.matches(URL(string: "HTTP://H.TEST:9/")!))
        XCTAssertFalse(origin.matches(URL(string: "http://h.test:10/")!))
        XCTAssertFalse(origin.matches(URL(string: "http://other.test:9/")!))
        XCTAssertFalse(origin.matches(URL(string: "https://h.test:9/")!))
        XCTAssertFalse(origin.matches(URL(string: "file:///etc/passwd")!))
    }
}
