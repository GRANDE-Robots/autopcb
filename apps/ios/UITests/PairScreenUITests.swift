// PairScreenUITests.swift
// Responsibility: UI tests of the pair screen without autopcb serve: its controls,
// the license it opens, the unreachable message for a link that cannot connect, a
// cancelled pairing, and the phone language choosing the texts.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

/// The pair screen on a phone that has no real server to reach.
final class PairScreenUITests: XCTestCase {
    private let screen = PairScreen()

    override func setUp() {
        continueAfterFailure = false
    }

    /// The scan button's label on a phone with the given preferred languages.
    private func scanLabel(_ languages: String) -> String {
        screen.launch(languages: languages)
        let button = screen.app.buttons["scanButton"]
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        return button.label
    }

    func testUnpairedLaunchShowsPairScreenControls() {
        screen.launchUnpaired()
        XCTAssertTrue(screen.app.buttons["scanButton"].exists)
        XCTAssertTrue(screen.app.textFields["linkField"].exists)
        XCTAssertTrue(screen.app.buttons["pairButton"].exists)
    }

    func testUnreachableLinkShowsUnreachableMessage() {
        screen.launchUnpaired()
        screen.pair(with: "http://127.0.0.1:1/#token=x")
        XCTAssertTrue(screen.message().contains("Cannot reach the computer"))
    }

    func testACancelledPairingKeepsTheComputerOfBefore() throws {
        let before = try HeldServer(holding: false)
        let other = try HeldServer(holding: true)
        screen.launchUnpaired()
        screen.pair(with: before.link)
        // The page of this server cannot load, so the app offers to pair again.
        let again = screen.app.buttons["Pair again"]
        XCTAssertTrue(again.waitForExistence(timeout: 60), screen.app.debugDescription)
        again.tap()
        XCTAssertTrue(screen.app.buttons["pairButton"].waitForExistence(timeout: 10))
        screen.pair(with: other.link)
        screen.app.buttons["Cancel"].tap()
        other.answer()
        XCTAssertTrue(again.waitForExistence(timeout: 10))
        // A pairing that went on would now ask the other computer for its page.
        Thread.sleep(forTimeInterval: 5)
        XCTAssertEqual(other.asked, ["/api/info"])
        screen.forget()
    }

    func testTheAboutButtonOpensTheLicense() {
        screen.launchUnpaired()
        screen.app.buttons["aboutButton"].firstMatch.tap()
        let text = screen.app.textViews["aboutText"]
        XCTAssertTrue(text.waitForExistence(timeout: 10))
        let shown = text.value as? String ?? ""
        XCTAssertTrue(shown.contains("GRANDE Robots and Aaron John Sabu"), shown)
        XCTAssertTrue(shown.contains("GNU GENERAL PUBLIC LICENSE"), shown)
    }

    func testThePhoneLanguageChoosesTheTexts() {
        screen.launchUnpaired()
        let english = scanLabel("(en)")
        XCTAssertEqual(english, "Scan QR code")
        let translated = ["(es)", "(hi)", "(zh-Hans)"].map(scanLabel)
        XCTAssertEqual(Set(translated + [english, "scan_button"]).count, 5)
        XCTAssertEqual(scanLabel("(mr, hi)"), translated[1])
        XCTAssertEqual(scanLabel("(fr)"), english)
    }
}
