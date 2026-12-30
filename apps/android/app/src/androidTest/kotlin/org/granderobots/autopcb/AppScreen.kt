/*
 * AppScreen.kt: what the instrumented tests do to the app's screens: pair, wait, read the page.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.webkit.WebView
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.NoMatchingViewException
import androidx.test.espresso.action.ViewActions.click
import androidx.test.espresso.action.ViewActions.closeSoftKeyboard
import androidx.test.espresso.action.ViewActions.replaceText
import androidx.test.espresso.action.ViewActions.scrollTo
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/** Drives the pair screen and reads the page the main screen shows. */
class AppScreen {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()

    /** Types [link] into the pair screen and taps Pair. */
    fun pairWith(link: String) {
        onView(withId(R.id.link_input)).perform(scrollTo(), replaceText(link), closeSoftKeyboard())
        onView(withId(R.id.pair_button)).perform(scrollTo(), click())
    }

    /** Repeats [check] every 200 ms until it passes; rethrows its failure after 20 s. */
    fun eventually(check: () -> Unit) {
        val deadline = System.currentTimeMillis() + 20_000
        while (true) {
            try {
                return check()
            } catch (error: NoMatchingViewException) {
                if (System.currentTimeMillis() > deadline) throw error
            } catch (error: AssertionError) {
                if (System.currentTimeMillis() > deadline) throw error
            }
            Thread.sleep(200)
        }
    }

    /**
     * Evaluates [script] in [view].
     *
     * Outputs: the value as the JSON text WebView returns, so a string keeps its
     * quotes; "no answer" when the page does not answer within 5 s.
     */
    fun evaluate(view: WebView, script: String): String {
        val answer = LinkedBlockingQueue<String>()
        instrumentation.runOnMainSync { view.evaluateJavascript(script) { answer.put(it ?: "null") } }
        return answer.poll(5, TimeUnit.SECONDS) ?: "no answer"
    }

    /** The WebView of the main screen in front, or null without one. */
    fun mainWebView(): WebView? {
        var view: WebView? = null
        instrumentation.runOnMainSync {
            view = ActivityLifecycleMonitorRegistry.getInstance().getActivitiesInStage(Stage.RESUMED)
                .filterIsInstance<MainActivity>().firstOrNull()?.findViewById(R.id.web_view)
        }
        return view
    }

    /** Evaluates [script] in the WebView of the main screen in front; "no main screen" without one. */
    fun evaluateOnMainScreen(script: String): String =
        mainWebView()?.let { evaluate(it, script) } ?: "no main screen"
}
