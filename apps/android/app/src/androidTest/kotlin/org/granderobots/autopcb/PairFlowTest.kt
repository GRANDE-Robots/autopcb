/*
 * PairFlowTest.kt: drives the pair and main screens against a FakeServer: ready, token
 * rejected, unreachable, a stored token the server no longer accepts, and a pairing
 * that is forgotten.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.Espresso.openActionBarOverflowOrOptionsMenu
import androidx.test.espresso.action.ViewActions.click
import androidx.test.espresso.action.ViewActions.scrollTo
import androidx.test.espresso.assertion.ViewAssertions.matches
import androidx.test.espresso.matcher.ViewMatchers.isDisplayed
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.espresso.matcher.ViewMatchers.withText
import androidx.test.platform.app.InstrumentationRegistry
import org.hamcrest.Matchers.not
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/** Pairing over plain HTTP, driven on the device's screens against a fake server. */
class PairFlowTest {

    private val token = "test-token"
    private val server = FakeServer(token)
    private val store = PairingStore(InstrumentationRegistry.getInstrumentation().targetContext)
    private val screen = AppScreen()
    private val pageText = "document.body.textContent"

    @Before
    fun startServerAndForgetPairing() {
        server.start()
        store.clear()
    }

    @After
    fun stopServerAndForgetPairing() {
        server.stop()
        store.clear()
    }

    @Test
    fun readyServerOpensTheMainScreenLoadsThePageAndStoresThePairing() {
        ActivityScenario.launch(PairActivity::class.java).use {
            screen.pairWith("http://127.0.0.1:${server.port}/#token=$token")
            screen.eventually { assertEquals("\"AutoPCB\"", screen.evaluateOnMainScreen(pageText)) }
        }
        val saved = store.load()
        assertEquals(token, saved?.token)
        assertEquals(server.port, saved?.origin?.port)
    }

    @Test
    fun wrongTokenShowsRejectedMessageAndStoresNothing() {
        ActivityScenario.launch(PairActivity::class.java).use {
            screen.pairWith("http://127.0.0.1:${server.port}/#token=wrong")
            screen.eventually { onView(withId(R.id.pair_status)).check(matches(withText(R.string.status_token_rejected))) }
        }
        assertNull(store.load())
    }

    @Test
    fun stoppedServerShowsUnreachableMessageAndStoresNothing() {
        val port = server.port
        server.stop()
        ActivityScenario.launch(PairActivity::class.java).use {
            screen.pairWith("http://127.0.0.1:$port/#token=$token")
            screen.eventually { onView(withId(R.id.pair_status)).check(matches(withText(R.string.status_unreachable))) }
        }
        assertNull(store.load())
    }

    @Test
    fun storedTokenTheServerNoLongerAcceptsAsksToPairAgainAndTheNewLinkReplacesIt() {
        store.save(PairingLink(Origin("http", "127.0.0.1", server.port), "old-token"))
        ActivityScenario.launch(MainActivity::class.java).use {
            screen.eventually { onView(withId(R.id.overlay_text)).check(matches(withText(R.string.status_token_rejected))) }
            onView(withId(R.id.retry_button)).check(matches(not(isDisplayed())))
            assertEquals("old-token", store.load()?.token)
            onView(withId(R.id.pair_again_button)).perform(scrollTo(), click())
            screen.pairWith("http://127.0.0.1:${server.port}/#token=$token")
            screen.eventually { assertEquals("\"AutoPCB\"", screen.evaluateOnMainScreen(pageText)) }
        }
        assertEquals(token, store.load()?.token)
    }

    /** Opens the menu of the main screen and taps Forget this computer. */
    private fun askToForget() {
        openActionBarOverflowOrOptionsMenu(InstrumentationRegistry.getInstrumentation().targetContext)
        onView(withText(R.string.forget)).perform(click())
        onView(withText(R.string.forget_warning)).check(matches(isDisplayed()))
    }

    @Test
    fun aComputerIsForgottenOnlyAfterAYes() {
        store.save(PairingLink(Origin("http", "127.0.0.1", server.port), token))
        ActivityScenario.launch(MainActivity::class.java).use {
            askToForget()
            onView(withText(android.R.string.cancel)).perform(click())
            assertEquals(token, store.load()?.token)
            askToForget()
            onView(withId(android.R.id.button1)).perform(click())
            screen.eventually { onView(withId(R.id.pair_button)).check(matches(isDisplayed())) }
            assertNull(store.load())
        }
    }

    @Test
    fun closingTheMainScreenTakesTheWebViewOutOfItsLayout() {
        store.save(PairingLink(Origin("http", "127.0.0.1", server.port), token))
        val view = ActivityScenario.launch(MainActivity::class.java).use { screen.mainWebView() }
        assertNotNull(view)
        assertNull(view?.parent)
    }
}
