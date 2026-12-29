/*
 * AppLanguage.kt: chooses which of the phone's languages the app's texts are in.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.content.Context
import android.content.res.Configuration
import android.os.LocaleList

/**
 * Gives a context the first of the phone's languages that the app has texts for.
 *
 * Android would choose among the languages of every package that the app has loaded. Those
 * include the many of WebView once a page was shown, so that a language without texts here
 * could win, and the texts would then be in English.
 */
class AppLanguage {

    /** Returns [context] with that language alone, or with the phone's first when none is offered. */
    operator fun invoke(context: Context): Context {
        val chosen = context.resources.configuration.locales.getFirstMatch(OFFERED) ?: return context
        return context.createConfigurationContext(Configuration().apply { setLocales(LocaleList(chosen)) })
    }

    private companion object {
        /** The languages of `apps/texts.json`. */
        val OFFERED = arrayOf("en", "es", "hi", "zh-Hans")
    }
}
