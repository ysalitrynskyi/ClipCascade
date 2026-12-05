package com.clipcascade

import android.os.SystemClock

/**
 * One "share clipboard now" request from the Quick Settings tile, held until
 * JavaScript can act on it.
 *
 * The tile starts MainActivity, which used to forward the request as an event.
 * On a cold start there is no React context yet, and even with one the sync
 * service may still be connecting, so the event was lost and the tap did
 * nothing. The request is kept here instead and JavaScript collects it once a
 * connection is ready. It is a short-lived slot, not a queue: a request nobody
 * could serve in time is reported as expired rather than sent much later, when
 * the clipboard may hold something else.
 */
object PendingCapture {
    const val NONE = ""
    const val READY = "capture"
    const val EXPIRED = "expired"

    private const val TIMEOUT_MS = 60_000L
    private var requestedAt: Long? = null

    @Synchronized
    fun request() {
        requestedAt = SystemClock.elapsedRealtime()
    }

    /**
     * Collect the request. While the caller is not ready to send, a fresh
     * request stays in place; an expired one is always cleared and reported.
     */
    @Synchronized
    fun take(ready: Boolean): String {
        val at = requestedAt ?: return NONE
        if (SystemClock.elapsedRealtime() - at >= TIMEOUT_MS) {
            requestedAt = null
            return EXPIRED
        }
        if (!ready) return NONE
        requestedAt = null
        return READY
    }

    @Synchronized
    fun clear() {
        requestedAt = null
    }
}
