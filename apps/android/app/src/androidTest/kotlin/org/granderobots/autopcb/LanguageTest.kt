/*
 * LanguageTest.kt: the texts the app shows follow the phone's preferred languages.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.content.res.Configuration
import android.os.LocaleList
import android.webkit.WebView
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test

/** Checks of which language's app texts a phone's list of preferred languages selects. */
class LanguageTest {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext

    /** A web view adds its own languages to those that Android finds in the app. */
    @Before
    fun loadWebView() = instrumentation.runOnMainSync { WebView(context).destroy() }

    /** The retry label on a phone whose preferred languages are [tags], most preferred first. */
    private fun retry(tags: String): String {
        val configuration = Configuration(context.resources.configuration)
        configuration.setLocales(LocaleList.forLanguageTags(tags))
        return AppLanguage()(context.createConfigurationContext(configuration)).getString(R.string.retry)
    }

    @Test
    fun eachOfferedLanguageHasItsOwnText() {
        assertEquals("Retry", retry("en-US"))
        assertEquals(4, setOf(retry("en-US"), retry("es-MX"), retry("hi-IN"), retry("zh-CN")).size)
    }

    @Test
    fun simplifiedChineseIsChosenByScript() {
        assertEquals(retry("zh-CN"), retry("zh-Hans-SG"))
        assertEquals(retry("en-US"), retry("zh-TW"))
    }

    @Test
    fun theFirstOfferedLanguageInThePhoneListIsUsed() {
        assertEquals(retry("hi-IN"), retry("mr-IN,hi-IN"))
        assertEquals(retry("es-MX"), retry("fr-FR,zh-TW,es-MX,en-US"))
        assertEquals(retry("en-US"), retry("fr-FR"))
        assertEquals(retry("en-US"), retry("fr-FR,mr-IN"))
    }
}
