// PairScreen.swift
// Responsibility: what the UI tests do to the pair screen: open it with nothing
// paired, enter a link and read the message.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import XCTest

/// Drives the app's pair screen.
struct PairScreen {
    let app = XCUIApplication()

    /// Launches the app on a phone whose preferred languages are `languages`, written
    /// as the AppleLanguages list, most preferred first, such as "(mr, hi)".
    func launch(languages: String) {
        app.launchArguments = ["-AppleLanguages", languages]
        app.launch()
    }

    /// Launches the app in English and, when an earlier test left a pairing, forgets it.
    func launchUnpaired() {
        launch(languages: "(en)")
        if !app.buttons["pairButton"].waitForExistence(timeout: 10) {
            forget()
        }
        XCTAssertTrue(app.buttons["pairButton"].waitForExistence(timeout: 10))
    }

    /// Taps Forget this computer on the main screen and confirms it.
    func forget() {
        app.buttons["Forget this computer"].tap()
        app.alerts.buttons["Forget this computer"].tap()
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
