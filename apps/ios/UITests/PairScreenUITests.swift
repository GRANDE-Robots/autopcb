// PairScreenUITests.swift
// Responsibility: UI tests of the pair screen without a server: its controls and
// the unreachable message for a link that cannot connect.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

final class PairScreenUITests: XCTestCase {
    private let screen = PairScreen()

    override func setUp() {
        continueAfterFailure = false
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
}
