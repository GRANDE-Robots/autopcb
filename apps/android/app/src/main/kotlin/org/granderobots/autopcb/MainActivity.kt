/*
 * MainActivity.kt: the main screen: the paired page in a locked WebView plus connection overlays.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.annotation.SuppressLint
import android.content.Intent
import android.os.Bundle
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.view.ViewGroup
import android.webkit.WebView
import android.widget.Button
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog

/** Shows the paired AutoPCB page, or an overlay when the server cannot be used. */
class MainActivity : MenuActivity() {

    private val message = StatusMessage()
    private val infoClient = InfoClient()
    private lateinit var store: PairingStore
    private lateinit var background: BackgroundTask
    private lateinit var link: PairingLink
    private lateinit var webView: WebView
    private lateinit var overlay: View
    private lateinit var overlayText: TextView
    private lateinit var retryButton: Button
    private var reloadNeeded = true

    /** Opens the pair screen when nothing is stored, otherwise prepares the paired page. */
    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = PairingStore(this)
        val stored = store.load()
        if (stored == null) {
            startActivity(Intent(this, PairActivity::class.java))
            finish()
            return
        }
        link = stored
        setContentView(R.layout.activity_main)
        background = BackgroundTask(this)
        webView = findViewById(R.id.web_view)
        overlay = findViewById(R.id.overlay)
        overlayText = findViewById(R.id.overlay_text)
        retryButton = findViewById(R.id.retry_button)
        retryButton.setOnClickListener { check() }
        findViewById<Button>(R.id.pair_again_button).setOnClickListener { pairAgain() }

        WebView.setWebContentsDebuggingEnabled(false)
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
        }
        webView.webViewClient = OriginLockedClient(link.origin, link.pin, ::recreate) {
            showOverlay(message(it), it == ServerStatus.UNREACHABLE)
        }
        onBackPressedDispatcher.addCallback(this, back)
    }

    /**
     * Back closes what is open in the page, then returns to the place it showed before,
     * and leaves the app when there is neither, or when a message covers the page.
     */
    private val back = object : OnBackPressedCallback(true) {
        override fun handleOnBackPressed() {
            // What the page did under the message would not be seen.
            if (overlay.visibility == View.VISIBLE) return leave()
            webView.evaluateJavascript(PAGE_BACK) { went -> if (went != "true") leave() }
        }

        private fun leave() {
            isEnabled = false
            onBackPressedDispatcher.onBackPressed()
            isEnabled = true
        }
    }

    /**
     * Checks the server each time the app comes to the front. The page, and with it
     * the token, loads only after the check has seen the pinned certificate.
     */
    override fun onResume() {
        super.onResume()
        if (::link.isInitialized) check()
    }

    /** Releases the worker thread and the WebView, which must leave its layout before it is destroyed. */
    override fun onDestroy() {
        if (::link.isInitialized) {
            background.shutdown()
            (webView.parent as ViewGroup).removeView(webView)
            webView.destroy()
        }
        super.onDestroy()
    }

    /** Adds the Forget this computer item before the one of every menu. */
    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menuInflater.inflate(R.menu.main, menu)
        return super.onCreateOptionsMenu(menu)
    }

    /** Asks, because the phone alone cannot pair again, then clears the pairing. */
    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (item.itemId != R.id.forget) return super.onOptionsItemSelected(item)
        AlertDialog.Builder(this)
            .setTitle(R.string.forget)
            .setMessage(R.string.forget_warning)
            .setPositiveButton(R.string.forget) { _, _ ->
                store.clear()
                pairAgain()
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
        return true
    }

    private fun check() {
        overlayText.setText(R.string.status_checking)
        background.run({ infoClient(link) }) { status ->
            if (status == ServerStatus.READY) {
                overlay.visibility = View.GONE
                if (reloadNeeded) webView.loadUrl(link.loginUrl)
                reloadNeeded = false
            } else {
                showOverlay(message(status), status == ServerStatus.UNREACHABLE)
            }
        }
    }

    private fun showOverlay(text: Int, canRetry: Boolean) {
        reloadNeeded = true
        retryButton.visibility = if (canRetry) View.VISIBLE else View.GONE
        overlay.visibility = View.VISIBLE
        overlayText.setText(text) // last, because only a visible text is announced
    }

    private fun pairAgain() {
        startActivity(Intent(this, PairActivity::class.java))
        finish()
    }

    private companion object {
        /**
         * Closes the page's open dialog, or else goes back in the page's history, which
         * has a state for every place gone to, and tells whether there was either.
         */
        const val PAGE_BACK =
            "(() => { const open = document.querySelector('dialog[open]'); if (open) { open.close(); return true; } " +
                "if (history.state) { history.back(); return true; } return false; })()"
    }
}
