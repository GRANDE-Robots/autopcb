// PairScreen.swift
// Responsibility: what the UI tests do to the pair screen: open it with nothing
// paired, enter a link and read the message.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

/// Drives the app's pair screen.
struct PairScreen {
    let app = XCUIApplication()

    /// Launches the app and, when an earlier test left a pairing, forgets it.
    func launchUnpaired() {
        app.launch()
        if !app.buttons["pairButton"].waitForExistence(timeout: 10) {
            app.buttons["Forget this computer"].tap()
        }
        XCTAssertTrue(app.buttons["pairButton"].waitForExistence(timeout: 10))
    }

    /// Types a link into the pair screen and taps Pair.
    func pair(with link: String) {
        let field = app.textFields["linkField"]
        field.tap()
        field.typeText(link)
        app.buttons["pairButton"].tap()
    }

    /// The message under the Pair button; empty when none appears within 15 s.
    func message() -> String {
        let message = app.staticTexts["pairMessage"]
        return message.waitForExistence(timeout: 15) ? message.label : ""
    }
}
