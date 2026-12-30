/*
 * AboutActivity.kt: the text on the app's copyright, licenses and source code.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.os.Bundle
import android.widget.TextView

/** Shows `assets/licenses.txt`, which the build writes. */
class AboutActivity : LocalizedActivity() {

    /** Puts the text on the screen. */
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setTitle(R.string.about)
        setContentView(R.layout.activity_about)
        findViewById<TextView>(R.id.about_text).text =
            assets.open("licenses.txt").bufferedReader().use { it.readText() }
    }
}
