/*
 * OriginTest.kt: checks which URLs count as the paired origin.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

package org.granderobots.autopcb

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Checks of which URLs belong to the paired origin. */
class OriginTest {

    private val origin = Origin("http", "pc.local", 8765)

    @Test
    fun containsPagesOnTheSameSchemeHostAndPort() {
        assertTrue(origin.contains("http://pc.local:8765/"))
        assertTrue(origin.contains("http://PC.local:8765/api/info?x=1#frag"))
    }

    @Test
    fun excludesOtherHostPortOrScheme() {
        assertFalse(origin.contains("http://evil.example:8765/"))
        assertFalse(origin.contains("http://pc.local:9999/"))
        assertFalse(origin.contains("https://pc.local:8765/"))
        assertFalse(origin.contains("http://pc.local.evil.example:8765/"))
        assertFalse(origin.contains("http://pc.local:8765@evil.example/"))
    }

    @Test
    fun excludesNonUrlsAndOtherSchemes() {
        assertFalse(origin.contains("javascript:alert(1)"))
        assertFalse(origin.contains("intent://x#Intent;end"))
        assertFalse(origin.contains("not a url"))
    }

    @Test
    fun missingPortMeansTheSchemeDefault() {
        assertEquals(Origin("http", "h", 80), Origin.from("http://h/x"))
        assertEquals(Origin("https", "h", 443), Origin.from("https://h/x"))
        assertNull(Origin.from("ftp://h/x"))
    }

    @Test
    fun httpsOriginIsSecureAndExcludesHttp() {
        val secure = Origin("https", "pc.local", 8765)
        assertTrue(secure.secure)
        assertFalse(origin.secure)
        assertTrue(secure.contains("https://pc.local:8765/api/info"))
        assertFalse(secure.contains("http://pc.local:8765/"))
    }
}
