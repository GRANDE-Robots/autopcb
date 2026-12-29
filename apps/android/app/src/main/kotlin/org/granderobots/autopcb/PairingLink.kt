/*
 * PairingLink.kt: a paired server's origin, access token and certificate pin.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

/**
 * What pairing yields: where the server is, the token that logs in and, over TLS, the
 * certificate the server must present.
 *
 * Inputs: the server [origin], its non-empty [token], and a [pin] exactly when the
 * origin is https.
 */
data class PairingLink(val origin: Origin, val token: String, val pin: CertificatePin? = null) {

    /** The page address that logs the web page in: `origin/#token=token`. */
    val loginUrl: String get() = "$origin/#token=$token"

    /** Hides the token so it never reaches a log. */
    override fun toString(): String = "PairingLink($origin)"
}
