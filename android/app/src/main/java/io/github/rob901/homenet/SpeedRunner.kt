package io.github.rob901.homenet

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.RequestBody
import okio.BufferedSink
import java.io.IOException
import java.security.SecureRandom
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

data class SpeedResult(val ping: Double, val down: Double, val up: Double)

/**
 * Speed test between this phone and the dashboard server (Wi-Fi + mesh + router),
 * not the internet. Same method as the web page: median of 6 pings, then 4 parallel
 * streams for 6 s each way, ignoring the first second while TCP ramps up.
 */
object SpeedRunner {
    private const val STREAMS = 4
    private const val PHASE = 6.0
    private const val WARMUP = 1.0
    private const val CHUNK = 64 * 1024
    private const val UP_SIZE = 8L shl 20   // bytes per upload request

    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .build()

    // Random, so nothing on the way can compress it.
    private val upData by lazy { ByteArray(CHUNK).also { SecureRandom().nextBytes(it) } }
    private val octets = "application/octet-stream".toMediaType()

    /** [onLive] gets (ping ms, down Mbit/s, up Mbit/s) as they become known. */
    suspend fun run(
        cfg: Config,
        onStep: (String) -> Unit,
        onLive: (Double?, Double?, Double?) -> Unit,
    ): SpeedResult {
        onStep("Testing latency…")
        val ping = ping(cfg)
        onLive(ping, null, null)
        onStep("Testing download…")
        val down = measure({ stop, add, calls -> downStream(cfg, stop, add, calls) }) { onLive(ping, it, null) }
        onLive(ping, down, null)
        onStep("Testing upload…")
        val up = measure({ stop, add, calls -> upStream(cfg, stop, add, calls) }) { onLive(ping, down, it) }
        onLive(ping, down, up)
        return SpeedResult(ping, down, up)
    }

    private suspend fun ping(cfg: Config): Double = withContext(Dispatchers.IO) {
        val times = (0 until 6).map { i ->
            val t0 = System.nanoTime()
            client.newCall(WifiApi.speedRequest(cfg, "/api/speed/ping?r=$i${System.nanoTime()}").build()).execute().use {
                if (!it.isSuccessful) throw WifiApiException("The dashboard server answered ${it.code}")
            }
            (System.nanoTime() - t0) / 1e6
        }.sorted()
        times[times.size / 2]  // median; skips the connection setup
    }

    /** Runs STREAMS copies of [stream] for PHASE seconds; Mbit/s after the warm-up. */
    private suspend fun measure(
        stream: (AtomicBoolean, (Long) -> Unit, ConcurrentLinkedQueue<Call>) -> Unit,
        live: (Double) -> Unit,
    ): Double = coroutineScope {
        val bytes = AtomicLong()
        val stop = AtomicBoolean(false)
        val calls = ConcurrentLinkedQueue<Call>()
        val jobs = (0 until STREAMS).map {
            launch(Dispatchers.IO) { stream(stop, { n -> bytes.addAndGet(n) }, calls) }
        }
        val t0 = System.nanoTime()
        var baseT = -1.0
        var baseB = 0L
        var rate = 0.0
        try {
            while (true) {
                delay(200)
                val t = (System.nanoTime() - t0) / 1e9
                val b = bytes.get()
                if (baseT < 0 && t >= WARMUP) { baseT = t; baseB = b }
                if (baseT >= 0 && t > baseT) {
                    rate = (b - baseB) * 8 / 1e6 / (t - baseT)
                    live(rate)
                }
                if (t >= PHASE) break
            }
        } finally {
            stop.set(true)
            calls.forEach { it.cancel() }
        }
        jobs.forEach { it.join() }
        if (bytes.get() == 0L) throw WifiApiException("The speed test got no data from the dashboard server")
        rate
    }

    private fun downStream(cfg: Config, stop: AtomicBoolean, add: (Long) -> Unit, calls: ConcurrentLinkedQueue<Call>) {
        val buf = ByteArray(CHUNK)
        while (!stop.get()) {
            val call = client.newCall(WifiApi.speedRequest(cfg, "/api/speed/down?r=${System.nanoTime()}").build())
            calls += call
            if (stop.get()) { call.cancel(); return }
            try {
                call.execute().use { r ->
                    if (!r.isSuccessful) return
                    val src = r.body.byteStream()
                    while (!stop.get()) {
                        val n = src.read(buf)
                        if (n < 0) break
                        add(n.toLong())
                    }
                }
            } catch (_: IOException) {
                return  // cancelled at the end of the phase, or the connection dropped
            }
        }
    }

    private fun upStream(cfg: Config, stop: AtomicBoolean, add: (Long) -> Unit, calls: ConcurrentLinkedQueue<Call>) {
        val body = object : RequestBody() {
            override fun contentType() = octets
            override fun contentLength() = UP_SIZE
            override fun writeTo(sink: BufferedSink) {
                var left = UP_SIZE
                while (left > 0) {
                    if (stop.get()) throw IOException("stopped")
                    val n = minOf(left, CHUNK.toLong()).toInt()
                    sink.write(upData, 0, n)
                    sink.flush()
                    add(n.toLong())
                    left -= n
                }
            }
        }
        while (!stop.get()) {
            val call = client.newCall(
                WifiApi.speedRequest(cfg, "/api/speed/up?r=${System.nanoTime()}").post(body).build())
            calls += call
            if (stop.get()) { call.cancel(); return }
            try {
                call.execute().use { if (!it.isSuccessful) return }
            } catch (_: IOException) {
                return
            }
        }
    }
}
