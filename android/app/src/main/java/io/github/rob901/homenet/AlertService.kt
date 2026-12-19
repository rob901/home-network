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
 */
class AlertService : Service() {

    companion object {
        private const val NOTIF_ID = 1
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
    private lateinit var cm: ConnectivityManager

    private val netCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            backoffMs = 5_000L
            connect()
        }

        override fun onLost(network: Network) {
            if (cm.activeNetwork == null) setState("No network")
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
        // Fires once right away for the current network, which starts the connection.
        cm.registerDefaultNetworkCallback(netCallback)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (socket == null) connect()
        return START_STICKY
    }

    override fun onDestroy() {
        generation.incrementAndGet()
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
        scope.launch {
            val cfg = ConfigStore.load(this@AlertService)
            if (!cfg.alertsReady || !cfg.alertsOn) {
                setState(if (cfg.alertsReady) "Off" else "Not set up")
                stopSelf()
                return@launch
            }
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
            setState("Connected")
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (!current()) return
            val m = runCatching { ntfyJson.decodeFromString(NtfyMessage.serializer(), text) }.getOrNull() ?: return
            when (m.event) {
                "open", "keepalive" -> setState("Connected")
                "message" -> {
                    AlertLog.add(this@AlertService, listOf(m))
                    Notifier.show(this@AlertService, cfg, m)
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
            scheduleReconnect()
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (!current()) return
            setState("Disconnected – retrying")
            scheduleReconnect()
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
