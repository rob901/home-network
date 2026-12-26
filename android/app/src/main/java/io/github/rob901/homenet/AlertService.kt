package io.github.rob901.homenet

import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import okhttp3.Credentials
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Keeps one WebSocket open to the home ntfy server and turns each message into
 * a notification. Runs as a foreground service (the small "Connected to home"
 * notification), so Android lets it keep the connection.
 *
 * Away from home with the VPN off, it listens to the public relay instead
 * (Config.relayTopic): short "connect the VPN" notes plus home's heartbeat,
 * every 15 min; silence for 40 min means home is down. Messages that arrived
 * while nothing listened (backlog) go quietly into the list with one summary.
 */
class AlertService : Service() {

    companion object {
        private const val NOTIF_ID = 1
        private const val HOME_DOWN_ID = 2
        private const val HOME_SILENT_ID = 3
        private const val SUMMARY_ID = 4
        private const val RELAY_SUMMARY_ID = 5
        private const val HOME_SILENT_AFTER_S = 40 * 60L  // heartbeat every 15 min: two missed + slack
        private const val BACKLOG_GRACE_S = 10L           // older than the connection by this = backlog
        private const val BACKLOG_SETTLE_MS = 3_000L      // the backlog arrives in a burst; then summarise
        private const val HOME_DOWN_AFTER_MS = 5 * 60_000L   // longer than a Mac restart's usual gap
        private const val MAX_BACKOFF_MS = 5 * 60_000L
        private val _state = MutableStateFlow("Not started")
        val state: StateFlow<String> = _state

        fun start(ctx: Context) {
            try {
                ctx.startForegroundService(Intent(ctx, AlertService::class.java))
            } catch (_: IllegalStateException) {
                // Android 12+ refuses background starts unless the app is exempt
                // (after boot/update, or not battery-optimised). Opening the app starts it.
                _state.value = "Waiting – open the app to connect"
            }
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, AlertService::class.java))
            _state.value = "Off"
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)   // a stream: no read timeout
        .pingInterval(60, TimeUnit.SECONDS)      // notices a dead connection
        .build()
    private val generation = AtomicInteger(0)    // ignores events from old sockets
    private var socket: WebSocket? = null
    private var reconnectJob: Job? = null
    private var backoffMs = 5_000L
    private var homeDownJob: Job? = null
    private var homeOpenedS = 0L
    private lateinit var cm: ConnectivityManager

    // the relay (away, off the VPN)
    private val relayGeneration = AtomicInteger(0)
    private var relaySocket: WebSocket? = null
    private var relayReconnectJob: Job? = null
    private var relayBackoffMs = 5_000L
    private var watchJob: Job? = null
    @Volatile private var relayUp = false
    @Volatile private var relayOpenedS = 0L
    @Volatile private var lastBeatS = 0L
    @Volatile private var silentShown = false
    @Volatile private var awaySinceS = 0L

    // backlog: messages sent while nothing listened, summarised once they stop coming
    private val homeBacklog = mutableListOf<NtfyMessage>()
    private val relayBacklog = mutableListOf<NtfyMessage>()
    private var homeFlushJob: Job? = null
    private var relayFlushJob: Job? = null
    private lateinit var where: kotlinx.coroutines.flow.StateFlow<Where>

    private val netCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            // A new network (e.g. one home Wi-Fi to another): start afresh if it's home.
            backoffMs = 5_000L
            relayBackoffMs = 5_000L
            when (where.value) {
                Where.HOME -> connect()
                Where.AWAY -> connectRelay()
                Where.OFFLINE -> {}
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        Notifier.createChannels(this)
        ServiceCompat.startForeground(
            this, NOTIF_ID, serviceNotification("Connecting…"),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
        )
        cm = getSystemService(ConnectivityManager::class.java)
        where = Home.where(this)
        cm.registerDefaultNetworkCallback(netCallback)
        // Home: connect. Away or offline: drop the connection and stop retrying, so
        // nothing knocks on home's door from mobile data or the guest Wi-Fi.
        // Away: listen to the public relay instead (if set up).
        scope.launch {
            where.collect { w ->
                when (w) {
                    Where.HOME -> {
                        stopRelay()
                        awaySinceS = 0L
                        ConfigStore.setAwaySince(this@AlertService, 0L)
                        backoffMs = 5_000L
                        connect()
                    }
                    Where.AWAY -> {
                        val relay = ConfigStore.load(this@AlertService).relayTopic.isNotBlank()
                        goQuiet(if (relay) "Away – listening for short alerts" else "Away – alerts resume on home Wi-Fi")
                        markAway()
                        relayBackoffMs = 5_000L
                        connectRelay()
                    }
                    Where.OFFLINE -> {
                        goQuiet("No network")
                        stopRelay()
                        markAway()
                    }
                }
            }
        }
    }

    /** Stop connecting; messages sent meanwhile arrive on the next connect (ntfy keeps them). */
    private fun goQuiet(state: String) {
        reconnectJob?.cancel()
        homeDownJob?.cancel()
        homeDownJob = null
        generation.incrementAndGet()
        socket?.cancel()
        socket = null
        Notifier.cancel(this, HOME_DOWN_ID)
        setState(state)
    }

    /** At home but no connection: warn once if it lasts, not on every retry. */
    private fun connectionFailing() {
        if (homeDownJob != null) return
        homeDownJob = scope.launch {
            delay(HOME_DOWN_AFTER_MS)
            if (where.value == Where.HOME && _state.value != "Connected") {
                Notifier.homeDown(this@AlertService, HOME_DOWN_ID, ConfigStore.load(this@AlertService))
            }
        }
    }

    private fun connectionOk() {
        homeDownJob?.cancel()
        homeDownJob = null
        Notifier.cancel(this, HOME_DOWN_ID)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (socket == null && where.value == Where.HOME) connect()
        if (relaySocket == null && where.value == Where.AWAY) connectRelay()
        return START_STICKY
    }

    override fun onDestroy() {
        generation.incrementAndGet()
        relayGeneration.incrementAndGet()
        relaySocket?.close(1000, null)
        try {
            cm.unregisterNetworkCallback(netCallback)
        } catch (_: IllegalArgumentException) {
        }
        socket?.close(1000, null)
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun connect() {
        reconnectJob?.cancel()
        if (where.value != Where.HOME) return
        scope.launch {
            val cfg = ConfigStore.load(this@AlertService)
            if (!cfg.alertsReady || !cfg.alertsOn) {
                setState(if (cfg.alertsReady) "Off" else "Not set up")
                stopSelf()
                return@launch
            }
            if (where.value != Where.HOME) return@launch
            val gen = generation.incrementAndGet()
            socket?.cancel()
            val since = ConfigStore.lastId(this@AlertService)
            val base = cfg.ntfyUrl.trimEnd('/')
                .replaceFirst("https://", "wss://").replaceFirst("http://", "ws://")
            val url = "$base/${cfg.topics}/ws" + if (since.isNotEmpty()) "?since=$since" else ""
            val req = Request.Builder()
                .url(url)
                .header("Authorization", Credentials.basic(cfg.ntfyUser, cfg.ntfyPassword))
                .build()
            setState("Connecting…")
            socket = client.newWebSocket(req, Listener(gen, cfg))
        }
    }

    private fun scheduleReconnect() {
        reconnectJob?.cancel()
        val wait = backoffMs
        backoffMs = (backoffMs * 2).coerceAtMost(MAX_BACKOFF_MS)
        reconnectJob = scope.launch {
            delay(wait)
            connect()
        }
    }

    private inner class Listener(private val gen: Int, private val cfg: Config) : WebSocketListener() {
        private fun current() = gen == generation.get()

        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (!current()) return
            backoffMs = 5_000L
            homeOpenedS = System.currentTimeMillis() / 1000
            setState("Connected")
            connectionOk()
            // home's full messages flow again: the relay's short notes are redundant
            Notifier.cancelRelay(this@AlertService)
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (!current()) return
            val m = runCatching { ntfyJson.decodeFromString(NtfyMessage.serializer(), text) }.getOrNull() ?: return
            when (m.event) {
                "open", "keepalive" -> setState("Connected")
                "message" -> {
                    AlertLog.add(this@AlertService, listOf(m))
                    if (m.time < homeOpenedS - BACKLOG_GRACE_S) queueBacklog(m, fromRelay = false)
                    else Notifier.show(this@AlertService, cfg, m)
                    scope.launch { ConfigStore.setLastId(this@AlertService, m.id) }
                }
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (!current()) return
            setState(
                when (response?.code) {
                    401, 403 -> "Login refused by ntfy"
                    null -> "Can't reach home (${t.javaClass.simpleName}) – retrying"
                    else -> "ntfy answered ${response.code} – retrying"
                }
            )
            connectionFailing()
            scheduleReconnect()
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (!current()) return
            setState("Disconnected – retrying")
            connectionFailing()
            scheduleReconnect()
        }
    }

    // ---- backlog ----

    private fun queueBacklog(m: NtfyMessage, fromRelay: Boolean) {
        synchronized(homeBacklog) { (if (fromRelay) relayBacklog else homeBacklog).add(m) }
        val job = scope.launch {
            delay(BACKLOG_SETTLE_MS)
            flushBacklog(fromRelay)
        }
        if (fromRelay) { relayFlushJob?.cancel(); relayFlushJob = job }
        else { homeFlushJob?.cancel(); homeFlushJob = job }
    }

    /** One missed message: shown as usual. More: one "N alerts while you were away". */
    private suspend fun flushBacklog(fromRelay: Boolean) {
        val list = synchronized(homeBacklog) {
            val b = if (fromRelay) relayBacklog else homeBacklog
            b.toList().also { b.clear() }
        }
        if (list.isEmpty()) return
        val cfg = ConfigStore.load(this)
        when {
            list.size == 1 && fromRelay -> Notifier.relay(this, cfg, list[0])
            list.size == 1 -> Notifier.show(this, cfg, list[0])
            else -> Notifier.summary(this, cfg, if (fromRelay) RELAY_SUMMARY_ID else SUMMARY_ID, list, fromRelay)
        }
    }

    // ---- the relay (away, off the VPN) ----

    /** Remember when the phone left home (kept across restarts; not reset by Away <-> Offline). */
    private suspend fun markAway() {
        var s = ConfigStore.awaySince(this)
        if (s == 0L) {
            s = System.currentTimeMillis() / 1000
            ConfigStore.setAwaySince(this, s)
        }
        awaySinceS = s
    }

    private fun connectRelay() {
        relayReconnectJob?.cancel()
        scope.launch {
            val cfg = ConfigStore.load(this@AlertService)
            if (!cfg.alertsOn || cfg.relayTopic.isBlank() || where.value != Where.AWAY) return@launch
            val gen = relayGeneration.incrementAndGet()
            relaySocket?.cancel()
            relayUp = false
            // from where this phone left off (first time: the last hour, for the latest heartbeat)
            val since = ConfigStore.lastRelayId(this@AlertService).ifEmpty { "1h" }
            val base = cfg.relayUrl.trimEnd('/')
                .replaceFirst("https://", "wss://").replaceFirst("http://", "ws://")
            relaySocket = client.newWebSocket(
                Request.Builder().url("$base/${cfg.relayTopic}/ws?since=$since").build(),
                RelayListener(gen, cfg),
            )
            startWatch()
        }
    }

    private fun stopRelay() {
        relayGeneration.incrementAndGet()
        relayReconnectJob?.cancel()
        watchJob?.cancel()
        watchJob = null
        relaySocket?.cancel()
        relaySocket = null
        relayUp = false
        relayOpenedS = 0L
        silentShown = false
        Notifier.cancel(this, HOME_SILENT_ID)
    }

    private fun scheduleRelayReconnect() {
        relayReconnectJob?.cancel()
        val wait = relayBackoffMs
        relayBackoffMs = (relayBackoffMs * 2).coerceAtMost(MAX_BACKOFF_MS)
        relayReconnectJob = scope.launch {
            delay(wait)
            connectRelay()
        }
    }

    /**
     * Every minute while away: no heartbeat for 40 min although the phone reaches
     * the relay = home is down. Says so once; "checking in again" when it's back.
     */
    private fun startWatch() {
        if (watchJob?.isActive == true) return
        watchJob = scope.launch {
            while (true) {
                delay(60_000)
                if (where.value != Where.AWAY || !relayUp || silentShown) continue
                val now = System.currentTimeMillis() / 1000
                val ref = if (lastBeatS > 0) lastBeatS else relayOpenedS
                if (ref > 0 && now - ref > HOME_SILENT_AFTER_S) {
                    silentShown = true
                    Notifier.homeSilent(this@AlertService, ConfigStore.load(this@AlertService),
                        HOME_SILENT_ID, (now - ref) / 60)
                }
            }
        }
    }

    private fun heartbeat(t: Long) {
        if (t > lastBeatS) lastBeatS = t
        if (silentShown && System.currentTimeMillis() / 1000 - lastBeatS < HOME_SILENT_AFTER_S) {
            silentShown = false
            Notifier.homeBack(this, HOME_SILENT_ID)
        }
    }

    private inner class RelayListener(private val gen: Int, private val cfg: Config) : WebSocketListener() {
        private fun current() = gen == relayGeneration.get()

        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (!current()) return
            relayBackoffMs = 5_000L
            relayOpenedS = System.currentTimeMillis() / 1000
            relayUp = true
            if (where.value == Where.AWAY) setState("Away – short alerts come through the relay")
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (!current()) return
            val m = runCatching { ntfyJson.decodeFromString(NtfyMessage.serializer(), text) }.getOrNull() ?: return
            if (m.event != "message") return
            scope.launch { ConfigStore.setLastRelayId(this@AlertService, m.id) }
            when {
                "heartbeat" in m.tags -> heartbeat(m.time)
                m.time < awaySinceS -> {}   // sent while home: the full message came then
                m.time < relayOpenedS - BACKLOG_GRACE_S -> queueBacklog(m, fromRelay = true)
                else -> Notifier.relay(this@AlertService, cfg, m)
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (!current()) return
            relayUp = false
            if (where.value == Where.AWAY) setState("Away – can't reach the relay, retrying")
            scheduleRelayReconnect()
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (!current()) return
            relayUp = false
            if (where.value == Where.AWAY) setState("Away – relay disconnected, retrying")
            scheduleRelayReconnect()
        }
    }

    private fun setState(s: String) {
        if (_state.value == s) return
        _state.value = s
        try {
            NotificationManagerCompat.from(this).notify(NOTIF_ID, serviceNotification(s))
        } catch (_: SecurityException) {
        }
    }

    private fun serviceNotification(text: String) =
        NotificationCompat.Builder(this, Notifier.CH_SERVICE)
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle("Home alerts")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(
                PendingIntent.getActivity(
                    this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
                )
            )
            .build()
}
