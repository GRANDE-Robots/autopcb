/*
 * BackTest.kt: an enlarged board stays when the phone turns, and Back closes it, or returns
 * to the page's place before, before it leaves the app.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.content.pm.ActivityInfo
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.Espresso.pressBackUnconditionally
import androidx.test.espresso.assertion.ViewAssertions.matches
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.espresso.matcher.ViewMatchers.withText
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Before
import org.junit.Test

/** Turns the main screen and presses Back on it, with and without an open dialog in the page. */
class BackTest {

    private val token = "test-token"
    private val server = FakeServer(token)
    private val store = PairingStore(InstrumentationRegistry.getInstrumentation().targetContext)
    private val screen = AppScreen()

    @Before
    fun startPairedServer() {
        server.start()
        store.save(PairingLink(Origin("http", "127.0.0.1", server.port), token))
    }

    @After
    fun stopServerAndForgetPairing() {
        server.stop()
        store.clear()
    }

    @Test
    fun theEnlargedBoardStaysWhenThePhoneTurns() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            openDialog()
            scenario.onActivity { it.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE }
            screen.eventually { assertEquals("true", screen.evaluateOnMainScreen("innerWidth > innerHeight")) }
            assertEquals("1", openDialogs())
        }
    }

    @Test
    fun backClosesTheEnlargedBoardAndThenLeavesTheApp() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            openDialog()
            pressBackUnconditionally()
            screen.eventually { assertEquals("0", openDialogs()) }
            assertEquals(Lifecycle.State.RESUMED, scenario.state)
            pressBackUnconditionally()
            screen.eventually { assertNotEquals(Lifecycle.State.RESUMED, scenario.state) }
        }
    }

    @Test
    fun backReturnsToThePlaceBeforeAndThenLeavesTheApp() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            pageShown()
            screen.evaluateOnMainScreen("history.pushState({ place: 'jobs' }, '')")
            pressBackUnconditionally()
            screen.eventually { assertEquals("null", screen.evaluateOnMainScreen("history.state")) }
            assertEquals(Lifecycle.State.RESUMED, scenario.state)
            pressBackUnconditionally()
            screen.eventually { assertNotEquals(Lifecycle.State.RESUMED, scenario.state) }
        }
    }

    @Test
    fun backLeavesTheAppWhileAMessageCoversThePage() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            pageShown()
            screen.evaluateOnMainScreen("history.pushState({ place: 'jobs' }, '')")
            server.stop()
            scenario.moveToState(Lifecycle.State.STARTED)
            scenario.moveToState(Lifecycle.State.RESUMED) // which checks the computer again
            screen.eventually { onView(withId(R.id.overlay_text)).check(matches(withText(R.string.status_unreachable))) }
            pressBackUnconditionally()
            screen.eventually { assertNotEquals(Lifecycle.State.RESUMED, scenario.state) }
        }
    }

    private fun pageShown() = screen.eventually {
        assertEquals("\"AutoPCB\"", screen.evaluateOnMainScreen("document.body.textContent"))
    }

    /** Opens a dialog in the page, as an enlarged board is one. */
    private fun openDialog() {
        pageShown()
        screen.evaluateOnMainScreen("document.body.appendChild(document.createElement('dialog')).showModal()")
        assertEquals("1", openDialogs())
    }

    private fun openDialogs() = screen.evaluateOnMainScreen("document.querySelectorAll('dialog[open]').length")
}
