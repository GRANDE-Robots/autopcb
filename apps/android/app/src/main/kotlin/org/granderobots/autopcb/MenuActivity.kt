/*
 * MenuActivity.kt: the base of the screens whose menu opens the licenses.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.content.Intent
import android.view.Menu
import android.view.MenuItem

/** An activity with the menu item About and licenses. */
abstract class MenuActivity : LocalizedActivity() {

    /** Adds the item. */
    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menuInflater.inflate(R.menu.about, menu)
        return true
    }

    /** Opens the licenses. */
    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (item.itemId != R.id.about) return super.onOptionsItemSelected(item)
        startActivity(Intent(this, AboutActivity::class.java))
        return true
    }
}
