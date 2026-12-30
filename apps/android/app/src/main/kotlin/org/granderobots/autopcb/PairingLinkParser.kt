/*
 * PairingLinkParser.kt: turns the text of a pairing link into a PairingLink.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import java.net.URI
import java.net.URISyntaxException

/**
 * Parses `http://HOST:PORT/#token=TOKEN` or `https://HOST:PORT/#token=TOKEN&pin=SHA256`
 * as printed by `autopcb serve`.
 */
class PairingLinkParser {

    /**
     * Parses one pairing link.
     *
     * Inputs: link text; surrounding whitespace is ignored. The scheme must be http or
     * https, the path empty or `/`, there must be no query, and the fragment must carry
     * a `token=` value. An https link must also carry `pin=`, the certificate's SHA-256
     * as 64 hex digits; an http link must not. A missing port means the scheme's
     * default.
     * Outputs: the link, or null for anything else, including text after the link.
     */
    operator fun invoke(text: String): PairingLink? {
        val uri = try {
            URI(text.trim())
        } catch (_: URISyntaxException) {
            return null
        }
        if (uri.query != null || uri.rawPath !in setOf("", "/")) return null
        val origin = Origin.from(text.trim().substringBefore('#')) ?: return null
        val fields = uri.rawFragment?.split('&').orEmpty()
        val token = fields.firstOrNull { it.startsWith("token=") }?.removePrefix("token=")
        val pinText = fields.firstOrNull { it.startsWith("pin=") }?.removePrefix("pin=")
        if (token.isNullOrEmpty() || (pinText != null) != origin.secure) return null
        val pin = pinText?.let { CertificatePin.from(it) ?: return null }
        return PairingLink(origin, token, pin)
    }
}
