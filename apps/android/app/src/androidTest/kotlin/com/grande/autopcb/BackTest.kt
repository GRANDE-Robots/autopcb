/*
 * BackTest.kt: Back closes an enlarged board before it leaves the app.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package com.grande.autopcb

import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso.pressBackUnconditionally
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Before
import org.junit.Test

/** Presses Back on the main screen with and without an open dialog in the page. */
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
    fun backClosesTheEnlargedBoardAndThenLeavesTheApp() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            screen.eventually {
                assertEquals("\"AutoPCB\"", screen.evaluateOnMainScreen("document.body.textContent"))
            }
            screen.evaluateOnMainScreen("document.body.appendChild(document.createElement('dialog')).showModal()")
            assertEquals("1", openDialogs())
            pressBackUnconditionally()
            screen.eventually { assertEquals("0", openDialogs()) }
            assertEquals(Lifecycle.State.RESUMED, scenario.state)
            pressBackUnconditionally()
            screen.eventually { assertNotEquals(Lifecycle.State.RESUMED, scenario.state) }
        }
    }

    private fun openDialogs() = screen.evaluateOnMainScreen("document.querySelectorAll('dialog[open]').length")
}
