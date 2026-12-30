/*
 * CertificatePinTest.kt: checks that only the pinned certificate is trusted.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** Checks of the certificate pin: its digest, what it trusts, the host name and the digits it reads. */
class CertificatePinTest {

    private val certificate = CertificateFactory.getInstance("X.509")
        .generateCertificate(PEM.byteInputStream()) as X509Certificate

    @Test
    fun matchesTheSha256OfTheCertificateBytes() {
        assertTrue(CertificatePin(PIN).matches(certificate.encoded))
        assertFalse(CertificatePin(PIN).matches(certificate.encoded + 0))
        assertTrue(CertificatePin.from("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")!!.matches("abc".toByteArray()))
    }

    @Test
    fun trustsThePinnedCertificateAndNoOther() {
        CertificatePin(PIN).checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        assertThrows(CertificateException::class.java) {
            CertificatePin("0".repeat(64)).checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
        assertThrows(CertificateException::class.java) {
            CertificatePin(PIN).checkServerTrusted(emptyArray(), "ECDHE_ECDSA")
        }
        assertThrows(CertificateException::class.java) {
            CertificatePin(PIN).checkClientTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
    }

    @Test
    fun hostNameMustBeThePairedHost() {
        val verify = CertificatePin(PIN).hostnameVerifier(Origin("https", "[::1]", 8765))
        assertTrue(verify.verify("::1", null))
        assertFalse(verify.verify("evil.example", null))
        assertTrue(CertificatePin(PIN).hostnameVerifier(Origin("https", "pc.local", 1)).verify("PC.local", null))
    }

    @Test
    fun readsOnlySixtyFourHexDigits() {
        assertEquals(PIN, CertificatePin.from(PIN.uppercase())?.hex)
        assertNull(CertificatePin.from(PIN.drop(1)))
        assertNull(CertificatePin.from(PIN + "0"))
        assertNull(CertificatePin.from(""))
    }

    private companion object {
        const val PIN = "df4c0c347bd9e1e47e797307db1e87dd635b2e6b42fbccb1dfda7ffaab8b155e"
        val PEM = """
            -----BEGIN CERTIFICATE-----
            MIIBLzCB1qADAgECAhQ73h+gVLkWlVBXtYL7ooQ4Ur8nrDAKBggqhkjOPQQDAjAY
            MRYwFAYDVQQDDA1BdXRvUENCIHNlcnZlMB4XDTI2MTIxMDE5NDI1NFoXDTM2MTIw
            NzE5NDc1NFowGDEWMBQGA1UEAwwNQXV0b1BDQiBzZXJ2ZTBZMBMGByqGSM49AgEG
            CCqGSM49AwEHA0IABPise8dqUPDRdZh6OIJM3DswtoNmRftoeBh5yAwIVtnioB+G
            eGh8AOujlQ1rev+RTEGnZKucICScTRCsLgXOwH8wCgYIKoZIzj0EAwIDSAAwRQIh
            AJcXu1uauYLR/yo1hbRO+zAMMavAOrQSTZf4ATO8BORoAiAbgMVztPTuXxJIhaJG
            nc002mMyboEtkcrMN5+E3sVDgw==
            -----END CERTIFICATE-----
        """.trimIndent()
    }
}
