/*
 * StartupTest.kt: what the app's libraries run when it starts.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package com.grande.autopcb

import android.content.ComponentName
import android.content.pm.PackageManager
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertFalse
import org.junit.Test

/** Checks of the start-up tasks that libraries add to the merged manifest. */
class StartupTest {

    @Test
    fun noEmojiFontIsFetchedFromPlayServices() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val startup = context.packageManager.getProviderInfo(
            ComponentName(context, "androidx.startup.InitializationProvider"),
            PackageManager.GET_META_DATA,
        )
        assertFalse(startup.metaData.containsKey("androidx.emoji2.text.EmojiCompatInitializer"))
    }
}
