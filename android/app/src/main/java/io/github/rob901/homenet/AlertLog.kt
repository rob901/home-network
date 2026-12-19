package io.github.rob901.homenet

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.builtins.ListSerializer
import okhttp3.Credentials
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * The app's own history of network notifications: every message the alert
 * service receives, plus whatever ntfy still holds (pulled when the
 * Notifications page opens). Kept in app-private storage, which is excluded
 * from backups; the newest 300 messages, for 30 days at most.
 */
object AlertLog {
    private const val FILE = "alerts.json"
    private const val MAX = 300
    private const val KEEP_S = 30L * 86400
    private val listSer = ListSerializer(NtfyMessage.serializer())

    private val _items = MutableStateFlow<List<NtfyMessage>>(emptyList())
    val items: StateFlow<List<NtfyMessage>> = _items

    /** Time (s) of the newest message the user has seen on the Notifications page. */
    private val _seen = MutableStateFlow(0L)
    val seen: StateFlow<Long> = _seen

    /** Buttons pressed, by "messageId|label": "sending", "sent" or "failed". "sent" survives restarts. */
    private val _pressed = MutableStateFlow<Map<String, String>>(emptyMap())
    val pressed: StateFlow<Map<String, String>> = _pressed

    fun key(id: String, label: String) = "$id|$label"

    @Synchronized
    fun setPressed(ctx: Context, key: String, state: String) {
        load(ctx)
        _pressed.value = _pressed.value + (key to state)
        val sent = _pressed.value.filterValues { it == "sent" }.keys.toList().takeLast(300).toSet()
        prefs(ctx).edit().putStringSet("pressed", sent).apply()
    }

    private var loaded = false

    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()

    @Synchronized
    fun load(ctx: Context) {
        if (loaded) return
        loaded = true
        _seen.value = prefs(ctx).getLong("seen", 0L)
        _pressed.value = prefs(ctx).getStringSet("pressed", emptySet()).orEmpty().associateWith { "sent" }
        val f = File(ctx.filesDir, FILE)
        if (!f.exists()) return
        _items.value = try {
            prune(ntfyJson.decodeFromString(listSer, f.readText()))
        } catch (_: Exception) {
            emptyList()
        }
    }

    @Synchronized
    fun add(ctx: Context, msgs: List<NtfyMessage>) {
        load(ctx)
        val fresh = msgs.filter { it.event == "message" && it.id.isNotBlank() }
        if (fresh.isEmpty()) return
        val byId = LinkedHashMap<String, NtfyMessage>()
        (_items.value + fresh).forEach { byId[it.id] = it }
        val next = prune(byId.values.toList())
        if (next == _items.value) return
        _items.value = next
        save(ctx)
    }

    @Synchronized
    fun clear(ctx: Context) {
        load(ctx)
        _items.value = emptyList()
        save(ctx)
    }

    fun markSeen(ctx: Context) {
        val newest = _items.value.firstOrNull()?.time ?: return
        if (newest <= _seen.value) return
        _seen.value = newest
        prefs(ctx).edit().putLong("seen", newest).apply()
    }

    fun unread(): Int = _items.value.count { it.time > _seen.value }

    /** Pull everything ntfy still keeps for our topics (no notifications shown). */
    suspend fun backfill(ctx: Context, cfg: Config) = withContext(Dispatchers.IO) {
        if (!cfg.alertsReady) return@withContext
        val req = Request.Builder()
            .url(cfg.ntfyUrl.trimEnd('/') + "/${cfg.topics}/json?poll=1&since=all")
            .header("Authorization", Credentials.basic(cfg.ntfyUser, cfg.ntfyPassword))
            .build()
        val msgs = client.newCall(req).execute().use { r ->
            if (!r.isSuccessful) throw java.io.IOException("ntfy answered ${r.code}")
            r.body.string().lineSequence().filter { it.isNotBlank() }.mapNotNull {
                runCatching { ntfyJson.decodeFromString(NtfyMessage.serializer(), it) }.getOrNull()
            }.toList()
        }
        add(ctx, msgs)
    }

    private fun prune(list: List<NtfyMessage>): List<NtfyMessage> {
        val cutoff = System.currentTimeMillis() / 1000 - KEEP_S
        return list.filter { it.time >= cutoff }.sortedByDescending { it.time }.take(MAX)
    }

    private fun save(ctx: Context) {
        val f = File(ctx.filesDir, FILE)
        val tmp = File(ctx.filesDir, "$FILE.tmp")
        tmp.writeText(ntfyJson.encodeToString(listSer, _items.value))
        tmp.renameTo(f)
    }

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("alertlog", Context.MODE_PRIVATE)
}
