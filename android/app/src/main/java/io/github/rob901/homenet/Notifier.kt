package io.github.rob901.homenet

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.time.LocalTime

/** One message from the ntfy JSON stream (only the fields the app uses). */
@Serializable
data class NtfyMessage(
    val id: String = "",
    val time: Long = 0,
    val event: String = "",
    val topic: String = "",
    val title: String? = null,
    val message: String? = null,
    val priority: Int = 3,
    val tags: List<String> = emptyList(),
    val click: String? = null,
    val actions: List<NtfyAction> = emptyList(),
) {
    /** When the buttons stop mattering (unix s): the senders' "until-<time>" tag. */
    val until: Long? get() = tags.firstNotNullOfOrNull { it.removePrefix("until-").takeIf { t -> t != it }?.toLongOrNull() }

    /** Tags worth showing (not the app's own "until-" marker). */
    val shownTags: List<String> get() = tags.filterNot { it.startsWith("until-") }

    /** The question is over: its deadline passed, or (no deadline) it is a day old. */
    fun expired(nowS: Long = System.currentTimeMillis() / 1000): Boolean = nowS >= (until ?: (time + 86400))
}

@Serializable
data class NtfyAction(
    val action: String = "",
    val label: String = "",
    val url: String = "",
    val method: String = "POST",
    val headers: Map<String, String> = emptyMap(),
    val body: String = "",
    val clear: Boolean = false,
)

val ntfyJson = Json { ignoreUnknownKeys = true; isLenient = true }

object Notifier {
    // Channel per priority, so each can be tuned in Android's own settings too.
    const val CH_URGENT = "urgent"     // priority 5
    const val CH_PROBLEM = "problem"   // priority 4
    const val CH_WAITING = "waiting"   // priority 3
    const val CH_INFO = "info"         // priority 1-2
    const val CH_QUIET = "quiet"       // held back by quiet hours: shown, no sound
    const val CH_SERVICE = "service"   // the always-on connection notice

    fun createChannels(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        fun ch(id: String, name: String, imp: Int, desc: String) =
            NotificationChannel(id, name, imp).apply { description = desc }
        nm.createNotificationChannels(
            listOf(
                ch(CH_URGENT, "Urgent", NotificationManager.IMPORTANCE_HIGH, "Priority 5: failed, or internet about to drop"),
                ch(CH_PROBLEM, "Problems", NotificationManager.IMPORTANCE_HIGH, "Priority 4: heads-up or problem"),
                ch(CH_WAITING, "Waiting for you", NotificationManager.IMPORTANCE_DEFAULT, "Priority 3: waiting for you"),
                ch(CH_INFO, "FYI", NotificationManager.IMPORTANCE_LOW, "Priority 1-2: for information"),
                ch(CH_QUIET, "Quiet hours", NotificationManager.IMPORTANCE_LOW, "Alerts that arrived during quiet hours"),
                ch(CH_SERVICE, "Connection", NotificationManager.IMPORTANCE_MIN, "Shows the app is connected to home"),
            )
        )
    }

    fun inQuietHours(cfg: Config, now: LocalTime = LocalTime.now()): Boolean {
        if (!cfg.quietEnabled) return false
        val m = now.hour * 60 + now.minute
        return if (cfg.quietStart <= cfg.quietEnd) m in cfg.quietStart until cfg.quietEnd
        else m >= cfg.quietStart || m < cfg.quietEnd
    }

    fun channelFor(cfg: Config, priority: Int): String = when {
        inQuietHours(cfg) && priority < cfg.nightMinPriority -> CH_QUIET
        priority >= 5 -> CH_URGENT
        priority == 4 -> CH_PROBLEM
        priority == 3 -> CH_WAITING
        else -> CH_INFO
    }

    fun show(ctx: Context, cfg: Config, m: NtfyMessage) {
        val nmc = NotificationManagerCompat.from(ctx)
        if (!nmc.areNotificationsEnabled()) return
        val nid = m.id.hashCode()
        val title = m.title?.takeIf { it.isNotBlank() } ?: m.topic
        val text = m.message ?: ""

        // Tapping opens the message on the app's Notifications page (its link is a button there).
        val open = Intent(ctx, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(MainActivity.EXTRA_ALERT, m.id)
        val b = NotificationCompat.Builder(ctx, channelFor(cfg, m.priority))
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setWhen(if (m.time > 0) m.time * 1000 else System.currentTimeMillis())
            .setShowWhen(true)
            .setAutoCancel(true)
            .setPriority(if (m.priority >= 4) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(
                PendingIntent.getActivity(ctx, nid, open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            )

        // Buttons with a deadline: the notification goes away when it passes.
        val left = m.until?.let { it * 1000 - System.currentTimeMillis() }
        if (left != null && left > 0) b.setTimeoutAfter(left)
        val actions = if (left != null && left <= 0) emptyList() else m.actions
        actions.take(3).forEachIndexed { i, a ->
            val pi = when (a.action) {
                "view" -> PendingIntent.getActivity(
                    ctx, nid * 4 + i, Intent(Intent.ACTION_VIEW, Uri.parse(a.url)), PendingIntent.FLAG_IMMUTABLE
                )
                "http" -> PendingIntent.getBroadcast(
                    ctx, nid * 4 + i,
                    Intent(ctx, ActionReceiver::class.java)
                        .putExtra(ActionReceiver.EXTRA_ACTION, ntfyJson.encodeToString(NtfyAction.serializer(), a))
                        .putExtra(ActionReceiver.EXTRA_NOTIFICATION, nid)
                        .putExtra(ActionReceiver.EXTRA_TITLE, title)
                        .putExtra(ActionReceiver.EXTRA_MSG_ID, m.id),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
                )
                else -> null
            }
            if (pi != null) b.addAction(0, a.label, pi)
        }
        try {
            nmc.notify(nid, b.build())
        } catch (_: SecurityException) {
            // Notification permission was withdrawn; nothing to do.
        }
    }

    /** Silent confirmation that a button went through; disappears after 10 s. */
    fun done(ctx: Context, id: Int, title: String, text: String) {
        val b = NotificationCompat.Builder(ctx, CH_INFO)
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle(title)
            .setContentText(text)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setAutoCancel(true)
            .setTimeoutAfter(10_000)
        try {
            NotificationManagerCompat.from(ctx).notify(id, b.build())
        } catch (_: SecurityException) {
        }
    }

    /** A short note from the app itself (e.g. a button that failed). */
    fun note(ctx: Context, id: Int, title: String, text: String) {
        val b = NotificationCompat.Builder(ctx, CH_PROBLEM)
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
        try {
            NotificationManagerCompat.from(ctx).notify(id, b.build())
        } catch (_: SecurityException) {
        }
    }

    /** Home's alert server hasn't answered for a while although the phone is at home. */
    fun homeDown(ctx: Context, id: Int, cfg: Config) {
        val b = NotificationCompat.Builder(ctx, channelFor(cfg, 4))
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle("Home isn't answering")
            .setContentText("On home Wi-Fi, but no connection to the alert server (Mac mini) for 5 minutes.")
            .setOnlyAlertOnce(true)
            .setAutoCancel(true)
            .setContentIntent(
                android.app.PendingIntent.getActivity(
                    ctx, 0, android.content.Intent(ctx, MainActivity::class.java),
                    android.app.PendingIntent.FLAG_IMMUTABLE,
                )
            )
        try {
            NotificationManagerCompat.from(ctx).notify(id, b.build())
        } catch (_: SecurityException) {
        }
    }

    fun cancel(ctx: Context, id: Int) = NotificationManagerCompat.from(ctx).cancel(id)
}
