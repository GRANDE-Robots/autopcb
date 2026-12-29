/*
 * AboutTest.kt: the menu of the pair screen and of the main screen opens the licenses.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.Espresso.openActionBarOverflowOrOptionsMenu
import androidx.test.espresso.Espresso.pressBack
import androidx.test.espresso.action.ViewActions.click
import androidx.test.espresso.assertion.ViewAssertions.matches
import androidx.test.espresso.matcher.ViewMatchers.isDisplayed
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.espresso.matcher.ViewMatchers.withText
import androidx.test.platform.app.InstrumentationRegistry
import org.hamcrest.Matchers.allOf
import org.hamcrest.Matchers.containsString
import org.junit.After
import org.junit.Test

/** Reads the licenses as a user does, from both screens, and goes back. */
class AboutTest {

    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private val store = PairingStore(context)

    @After
    fun forgetPairing() = store.clear()

    @Test
    fun thePairScreenOpensTheLicenses() {
        store.clear()
        ActivityScenario.launch(PairActivity::class.java).use { readLicensesAndReturnTo(R.id.link_input) }
    }

    @Test
    fun theMainScreenOpensTheLicenses() {
        store.save(PairingLink(Origin("http", "127.0.0.1", 1), "test-token"))
        ActivityScenario.launch(MainActivity::class.java).use { readLicensesAndReturnTo(R.id.web_view) }
    }

    private fun readLicensesAndReturnTo(view: Int) {
        openActionBarOverflowOrOptionsMenu(context)
        onView(withText(R.string.about)).perform(click())
        onView(withId(R.id.about_text)).check(
            matches(
                allOf(
                    isDisplayed(),
                    withText(containsString("Copyright (C) 2026 GRANDE Robots and Aaron John Sabu")),
                    withText(containsString("Apache License")),
                    withText(containsString("GNU GENERAL PUBLIC LICENSE")),
                ),
            ),
        )
        pressBack()
        onView(withId(view)).check(matches(isDisplayed()))
    }
}
