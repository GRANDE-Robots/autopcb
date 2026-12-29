/*
 * CertificatePin.kt: trusts only the server certificate whose SHA-256 the pairing link carries.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.X509TrustManager

/**
 * A trust manager that accepts one certificate, named by its fingerprint.
 *
 * `autopcb serve` signs its own certificate, so no authority vouches for it; the
 * fingerprint in the pairing link does instead.
 *
 * Inputs: [hex], the SHA-256 of the certificate's DER bytes as 64 lower-case hex digits.
 */
class CertificatePin(val hex: String) : X509TrustManager {

    /** Says whether [der], a certificate's DER bytes, has this fingerprint. */
    fun matches(der: ByteArray): Boolean =
        MessageDigest.getInstance("SHA-256").digest(der).joinToString("") { "%02x".format(it) } == hex

    /** Accepts the chain only when its first certificate has this fingerprint. */
    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        if (chain.isEmpty() || !matches(chain[0].encoded)) {
            throw CertificateException("The server certificate does not match the pairing.")
        }
    }

    /** Refuses every client certificate; the app is never a server. */
    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException("Client certificates are not used.")
    }

    /** Names no authority, since none is trusted. */
    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

    /** A TLS socket factory that trusts this pin alone. */
    val socketFactory: SSLSocketFactory
        get() = SSLContext.getInstance("TLS").apply { init(null, arrayOf(this@CertificatePin), null) }
            .socketFactory

    /**
     * Accepts only the paired host. The certificate names no host, so this checks the
     * connection's own target; [checkServerTrusted] is what proves the server.
     */
    fun hostnameVerifier(origin: Origin) = HostnameVerifier { name, _ ->
        name.equals(origin.host.removeSurrounding("[", "]"), ignoreCase = true)
    }

    /** Hides nothing secret, but keeps log lines short. */
    override fun toString(): String = "CertificatePin(${hex.take(12)}…)"

    companion object {
        private val HEX = Regex("[0-9a-f]{64}")

        /**
         * Reads a fingerprint.
         *
         * Inputs: hex text in either case.
         * Outputs: the pin, or null unless the text is exactly 64 hex digits.
         */
        fun from(text: String): CertificatePin? =
            text.lowercase().takeIf { HEX.matches(it) }?.let { CertificatePin(it) }
    }
}
