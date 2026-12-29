/*
 * LocalizedActivity.kt: the base of the app's screens, which gives them the app's language.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.content.Context
import androidx.appcompat.app.AppCompatActivity

/** An activity whose texts are in the language that [AppLanguage] chooses. */
abstract class LocalizedActivity : AppCompatActivity() {

    /** Settles the language before the activity reads its first text. */
    override fun attachBaseContext(base: Context) = super.attachBaseContext(AppLanguage()(base))
}
