// TlsPairingUITests.swift
// Responsibility: UI tests that pair over HTTPS with two real autopcb serve
// servers: the pinned certificate loads the page; a wrong pin, another
// certificate and a wrong token are refused.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

/// Needs the servers that apps/pairing_servers.sh starts on this Mac and four of its
/// values in the environment: AUTOPCB_PORT_A, AUTOPCB_TOKEN_A, AUTOPCB_PIN_A and
/// AUTOPCB_PORT_B. xcodebuild passes each one named with the prefix TEST_RUNNER_.
final class TlsPairingUITests: XCTestCase {
    private let screen = PairScreen()

    override func setUp() {
        continueAfterFailure = false
    }

    /// A value printed by pairing_servers.sh; the test fails when it is missing.
    private func value(_ name: String) throws -> String {
        try XCTUnwrap(
            ProcessInfo.processInfo.environment[name],
            "Start apps/pairing_servers.sh and set TEST_RUNNER_\(name)")
    }

    /// Pairs with a link that must be refused and returns the message shown.
    private func refusal(port: String, token: String, pin: String) -> String {
        screen.launchUnpaired()
        screen.pair(with: "https://127.0.0.1:\(port)/#token=\(token)&pin=\(pin)")
        let message = screen.message()
        XCTAssertTrue(screen.app.buttons["pairButton"].exists)
        return message
    }

    /// Pairs with server A and returns its project's name on the page.
    private func pairedProject() throws -> XCUIElement {
        let link = try "https://127.0.0.1:\(value("AUTOPCB_PORT_A"))/"
            + "#token=\(value("AUTOPCB_TOKEN_A"))&pin=\(value("AUTOPCB_PIN_A"))"
        screen.launchUnpaired()
        screen.pair(with: link)
        let project = screen.app.webViews.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@", "PinnedBoard")).firstMatch
        XCTAssertTrue(project.waitForExistence(timeout: 30))
        return project
    }

    func testEndedPageProcessBringsThePageBack() throws {
        let project = try pairedProject()
        let ended = PageProcesses().end()
        print("ended page processes: \(ended)")
        XCTAssertFalse(ended.isEmpty)
        print("page went away: \(project.waitForNonExistence(timeout: 10))")
        let back = project.waitForExistence(timeout: 30)
        print("page came back: \(back)")
        print(screen.app.debugDescription)
        XCTAssertTrue(back)
    }

    func testPinnedCertificatePairsLoadsThePageAndForgets() throws {
        _ = try pairedProject()
        screen.app.buttons["Forget this computer"].tap()
        XCTAssertTrue(screen.app.buttons["pairButton"].waitForExistence(timeout: 10))
    }

    func testWrongPinIsReportedAsADifferentCertificate() throws {
        let message = try refusal(
            port: value("AUTOPCB_PORT_A"), token: value("AUTOPCB_TOKEN_A"),
            pin: String(repeating: "0", count: 64))
        XCTAssertTrue(message.contains("different certificate"), message)
    }

    func testAnotherCertificateIsReportedAsADifferentCertificate() throws {
        let message = try refusal(
            port: value("AUTOPCB_PORT_B"), token: value("AUTOPCB_TOKEN_A"),
            pin: value("AUTOPCB_PIN_A"))
        XCTAssertTrue(message.contains("different certificate"), message)
    }

    func testWrongTokenOverTlsIsRejected() throws {
        let message = try refusal(
            port: value("AUTOPCB_PORT_A"), token: "wrong", pin: value("AUTOPCB_PIN_A"))
        XCTAssertTrue(message.contains("rejected the access token"), message)
    }
}
