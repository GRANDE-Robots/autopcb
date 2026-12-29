/*
 * TlsPairFlowTest.kt: pairs over HTTPS with two real autopcb serve servers: the pinned
 * certificate loads the page, a wrong pin or another certificate is refused.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.webkit.WebView
import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.assertion.ViewAssertions.matches
import androidx.test.espresso.matcher.ViewMatchers.isDisplayed
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.espresso.matcher.ViewMatchers.withText
import androidx.test.platform.app.InstrumentationRegistry
import java.util.concurrent.CopyOnWriteArrayList
import org.hamcrest.Matchers.not
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/**
 * Needs the servers apps/pairing_servers.sh starts on the computer that runs the
 * emulator, reached at 10.0.2.2, and four of its values as instrumentation arguments:
 * autopcbPortA, autopcbTokenA, autopcbPinA and autopcbPortB.
 */
class TlsPairFlowTest {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val store = PairingStore(instrumentation.targetContext)
    private val screen = AppScreen()
    private val token = argument("autopcbTokenA")
    private val pinA = argument("autopcbPinA")
    private val originA = Origin("https", "10.0.2.2", argument("autopcbPortA").toInt())
    private val originB = Origin("https", "10.0.2.2", argument("autopcbPortB").toInt())
    private val projects = "(document.getElementById('projects') || {}).textContent || null"
    private val pageText = "document.body.textContent"
    private val emptyPage = "\"\""

    private fun argument(name: String): String =
        requireNotNull(InstrumentationRegistry.getArguments().getString(name)) {
            "Start apps/pairing_servers.sh and pass -Pandroid.testInstrumentationRunnerArguments.$name"
        }

    @Before
    @After
    fun forgetPairing() = store.clear()

    private fun refusedOnThePairScreen(link: String, message: Int) {
        ActivityScenario.launch(PairActivity::class.java).use {
            screen.pairWith(link)
            screen.eventually { onView(withId(R.id.pair_status)).check(matches(withText(message))) }
        }
        assertNull(store.load())
    }

    /** Loads [url] in a new WebView locked to [origin] and [pin]; the list receives every failure. */
    private fun open(origin: Origin, pin: String, url: String): Pair<WebView, List<ServerStatus>> {
        val failures = CopyOnWriteArrayList<ServerStatus>()
        lateinit var view: WebView
        instrumentation.runOnMainSync {
            view = WebView(instrumentation.targetContext)
            view.settings.javaScriptEnabled = true
            view.settings.domStorageEnabled = true
            view.webViewClient = OriginLockedClient(
                origin,
                CertificatePin(pin),
                onRendererGone = { failures.add(ServerStatus.UNREACHABLE) },
                onFailure = { failures.add(it) },
            )
            view.loadUrl(url)
        }
        return view to failures
    }

    /** Checks that [view] reported an untrusted certificate, nothing else, and shows no page. */
    private fun assertRefused(view: WebView, failures: List<ServerStatus>) {
        screen.eventually { assertEquals(listOf(ServerStatus.UNTRUSTED), failures) }
        assertEquals(emptyPage, screen.evaluate(view, pageText))
        assertEquals(listOf(ServerStatus.UNTRUSTED), failures)
    }

    @Test
    fun pinnedCertificatePairsAndTheMainScreenLoadsThePage() {
        ActivityScenario.launch(PairActivity::class.java).use {
            screen.pairWith("$originA/#token=$token&pin=$pinA")
            screen.eventually { assertEquals("\"PinnedBoard\"", screen.evaluateOnMainScreen(projects)) }
            onView(withId(R.id.overlay)).check(matches(not(isDisplayed())))
        }
        assertEquals(pinA, store.load()?.pin?.hex)
    }

    @Test
    fun wrongPinIsRefusedOnThePairScreen() =
        refusedOnThePairScreen("$originA/#token=$token&pin=${"0".repeat(64)}", R.string.status_untrusted)

    @Test
    fun anotherCertificateIsRefusedOnThePairScreen() =
        refusedOnThePairScreen("$originB/#token=$token&pin=$pinA", R.string.status_untrusted)

    @Test
    fun wrongTokenOverTlsIsRejectedOnThePairScreen() =
        refusedOnThePairScreen("$originA/#token=wrong&pin=$pinA", R.string.status_token_rejected)

    @Test
    fun storedPairingWhoseServerPresentsAnotherCertificateShowsTheWarningNotThePage() {
        store.save(PairingLink(originB, token, CertificatePin(pinA)))
        ActivityScenario.launch(MainActivity::class.java).use {
            screen.eventually { onView(withId(R.id.overlay_text)).check(matches(withText(R.string.status_untrusted))) }
            assertEquals(emptyPage, screen.evaluateOnMainScreen(pageText))
        }
    }

    @Test
    fun webViewLoadsThePageFromThePinnedCertificateAndRefusesAnotherOneOnTheSameHost() {
        val (pinned, pinnedFailures) = open(originA, pinA, "$originA/#token=$token")
        screen.eventually { assertEquals("\"PinnedBoard\"", screen.evaluate(pinned, projects)) }
        assertEquals(emptyList<ServerStatus>(), pinnedFailures)

        val (other, otherFailures) = open(originB, pinA, "$originB/")
        assertRefused(other, otherFailures)
    }

    @Test
    fun webViewRefusesAPinThatDoesNotMatchTheCertificate() {
        val (view, failures) = open(originB, "0".repeat(64), "$originB/")
        assertRefused(view, failures)
    }
}
