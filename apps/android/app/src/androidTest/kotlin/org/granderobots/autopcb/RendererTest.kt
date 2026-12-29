/*
 * RendererTest.kt: the main screen outlives the process that renders its page.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNotSame
import org.junit.Before
import org.junit.Test

/** Kills the page's renderer, as Android does when memory runs out. */
class RendererTest {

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
    fun killedRendererBringsThePageBackInsteadOfClosingTheApp() {
        ActivityScenario.launch(MainActivity::class.java).use {
            waitForPage()
            val dead = screen.mainWebView()
            InstrumentationRegistry.getInstrumentation().runOnMainSync { dead?.loadUrl("chrome://kill") }
            screen.eventually {
                val current = screen.mainWebView()
                assertNotNull(current)
                assertNotSame(dead, current)
            }
            waitForPage()
        }
    }

    private fun waitForPage() = screen.eventually {
        assertEquals("\"AutoPCB\"", screen.evaluateOnMainScreen("document.body.textContent"))
    }
}
