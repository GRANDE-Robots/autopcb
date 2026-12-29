/*
 * OriginLockedClient.kt: keeps a WebView on the paired origin and certificate and reports load errors.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import android.net.http.SslCertificate
import android.net.http.SslError
import android.os.Build
import android.webkit.RenderProcessGoneDetail
import android.webkit.SslErrorHandler
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient

/**
 * A WebViewClient that never leaves [origin] and, over TLS, trusts only [pin].
 *
 * Inputs: the paired [origin], its certificate [pin] (null for http),
 * [onRendererGone], called when the process that renders the page has died and the
 * WebView can no longer be used, and [onFailure], called with UNREACHABLE when the
 * page itself fails to load and with UNTRUSTED when a connection presents a
 * certificate other than the pinned one.
 */
class OriginLockedClient(
    private val origin: Origin,
    private val pin: CertificatePin?,
    private val onRendererGone: () -> Unit,
    private val onFailure: (ServerStatus) -> Unit,
) : WebViewClient() {

    /** Refuses, without opening anything else, every navigation to another origin. */
    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
        !origin.contains(request.url.toString())

    /** Reports a failed load of the main frame; failed sub-resources are ignored. */
    override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
        if (request.isForMainFrame) onFailure(ServerStatus.UNREACHABLE)
    }

    /**
     * Proceeds only for the paired origin presenting the pinned certificate and
     * cancels every other connection. The app's network security config trusts no
     * authority, so every HTTPS connection arrives here, not only self-signed ones.
     */
    override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
        val der = encoded(error.certificate)
        if (pin != null && der != null && origin.contains(error.url) && pin.matches(der)) {
            handler.proceed()
        } else {
            handler.cancel()
            onFailure(ServerStatus.UNTRUSTED)
        }
    }

    /** Keeps the app alive; Android closes it when a client leaves a dead renderer unhandled. */
    override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
        onRendererGone()
        return true
    }

    private fun encoded(certificate: SslCertificate): ByteArray? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            certificate.x509Certificate?.encoded
        } else {
            SslCertificate.saveState(certificate).getByteArray("x509-certificate")
        }
}
