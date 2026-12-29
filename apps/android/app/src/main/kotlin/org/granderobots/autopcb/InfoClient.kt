/*
 * InfoClient.kt: asks a server's /api/info who it is and whether the token is right.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.cert.CertificateException
import javax.net.ssl.HttpsURLConnection

/**
 * Calls `GET {origin}/api/info` with the bearer token.
 *
 * Inputs: [timeoutMs], the connect and read timeout in milliseconds.
 */
class InfoClient(
    private val timeoutMs: Int = 4000,
    private val classify: ServerStatusClassifier = ServerStatusClassifier(),
) {

    /**
     * Asks one server about itself. Blocks, so call it off the main thread.
     *
     * Outputs: UNTRUSTED when a TLS server presents a certificate other than the
     * pinned one, UNREACHABLE on any other IOException or timeout, NOT_AUTOPCB when
     * the status is not 200, otherwise the classified reply.
     */
    operator fun invoke(link: PairingLink): ServerStatus {
        val connection = URL("${link.origin}/api/info").openConnection() as HttpURLConnection
        val pin = link.pin
        if (connection is HttpsURLConnection && pin != null) {
            connection.sslSocketFactory = pin.socketFactory
            connection.hostnameVerifier = pin.hostnameVerifier(link.origin)
        }
        return try {
            connection.connectTimeout = timeoutMs
            connection.readTimeout = timeoutMs
            connection.setRequestProperty("Authorization", "Bearer ${link.token}")
            if (connection.responseCode != HttpURLConnection.HTTP_OK) {
                ServerStatus.NOT_AUTOPCB
            } else {
                classify(connection.inputStream.use { it.readBytes().decodeToString() })
            }
        } catch (failure: IOException) {
            val untrusted = generateSequence<Throwable>(failure) { it.cause }.any { it is CertificateException }
            if (untrusted) ServerStatus.UNTRUSTED else ServerStatus.UNREACHABLE
        } finally {
            connection.disconnect()
        }
    }
}
