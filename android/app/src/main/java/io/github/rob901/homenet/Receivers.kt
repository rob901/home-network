package io.github.rob901.homenet

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.util.concurrent.TimeUnit

/** Starts the alert connection after the phone restarts or the app is updated. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val cfg = ConfigStore.load(ctx)
                if (cfg.alertsReady && cfg.alertsOn) AlertService.start(ctx)
            } finally {
                pending.finish()
            }
        }
    }
}

/** Runs a notification's "http" button (approve, postpone, ...) as ntfy defines it. */
class ActionReceiver : BroadcastReceiver() {
    companion object {
        const val EXTRA_ACTION = "action"
        const val EXTRA_NOTIFICATION = "notification"
        const val EXTRA_TITLE = "title"
        const val EXTRA_MSG_ID = "msg_id"
        private val client = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .build()
    }

    override fun onReceive(ctx: Context, intent: Intent) {
        val a = intent.getStringExtra(EXTRA_ACTION)
            ?.let { runCatching { ntfyJson.decodeFromString(NtfyAction.serializer(), it) }.getOrNull() }
            ?: return
        val nid = intent.getIntExtra(EXTRA_NOTIFICATION, 0)
        val title = intent.getStringExtra(EXTRA_TITLE) ?: "Home"
        val pressKey = intent.getStringExtra(EXTRA_MSG_ID)?.let { AlertLog.key(it, a.label) }
        pressKey?.let { AlertLog.setPressed(ctx, it, "sending") }
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                // Away (mobile data, guest Wi-Fi): don't knock on home's door; say why instead.
                if (Home.now(ctx, ConfigStore.load(ctx)) != Where.HOME) {
                    pressKey?.let { AlertLog.setPressed(ctx, it, "failed") }
                    toast(ctx, "✕ Away from home: press \"${a.label}\" again on home Wi-Fi")
                    return@launch
                }
                val method = a.method.uppercase().ifBlank { "POST" }
                val body = if (method == "GET" || method == "HEAD") null
                else a.body.toRequestBody("text/plain".toMediaTypeOrNull())
                val req = Request.Builder().url(a.url).method(method, body).apply {
                    a.headers.forEach { (k, v) -> header(k, v) }
                }.build()
                val ok = client.newCall(req).execute().use { it.isSuccessful }
                pressKey?.let { AlertLog.setPressed(ctx, it, if (ok) "sent" else "failed") }
                if (ok) {
                    toast(ctx, "✓ Sent: ${a.label}")
                    // a "done" line that clears itself; replaces the alert when the button clears it
                    Notifier.done(ctx, if (a.clear) nid else nid + 2, "✓ ${a.label}: done", title)
                } else {
                    toast(ctx, "✕ ${a.label} didn't go through")
                    Notifier.note(ctx, nid + 1, "\"${a.label}\" didn't go through", title)
                }
            } catch (e: Exception) {
                pressKey?.let { AlertLog.setPressed(ctx, it, "failed") }
                toast(ctx, "✕ ${a.label}: can't reach home")
                Notifier.note(ctx, nid + 1, "\"${a.label}\" didn't go through", "$title – can't reach home")
            } finally {
                pending.finish()
            }
        }
    }
}

/**
 * Setup over USB: `make android-setup` sends the logins with
 *   adb shell am broadcast -a io.github.rob901.homenet.SETUP --es config '<json>'
 * The manifest requires android.permission.DUMP, which the adb shell has and
 * ordinary apps can't get, so nothing else on the phone can change the setup.
 * Fields not in the JSON keep their current values.
 */
class SetupReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val incoming = intent.getStringExtra("config") ?: return
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
                val current = json.encodeToJsonElement(Config.serializer(), ConfigStore.load(ctx)).jsonObject
                val merged = JsonObject(current + json.parseToJsonElement(incoming).jsonObject)
                val cfg = json.decodeFromJsonElement(Config.serializer(), merged)
                ConfigStore.save(ctx, cfg)
                if (cfg.alertsReady && cfg.alertsOn) AlertService.start(ctx)
                pending.resultCode = 1
                pending.resultData = "saved (alerts ${if (cfg.alertsReady) "ready" else "missing login"}, " +
                    "status ${if (cfg.statusReady) "ready" else "missing token"})"
            } catch (e: Exception) {
                pending.resultCode = 0
                pending.resultData = "failed: ${e.javaClass.simpleName}"
            } finally {
                pending.finish()
            }
        }
    }
}

private fun toast(ctx: Context, text: String) =
    android.os.Handler(android.os.Looper.getMainLooper()).post {
        android.widget.Toast.makeText(ctx.applicationContext, text, android.widget.Toast.LENGTH_SHORT).show()
    }
