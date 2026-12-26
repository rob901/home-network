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

    // ---- away from home, off the VPN (the public relay) ----
    private const val RELAY_TAG = "relay"     // relay notes: cleared once home's full messages arrive

    /** Opens the app; with a message id, on the Notifications page (away: "connect the VPN"). */
    private fun openApp(ctx: Context, req: Int, alertId: String? = null): PendingIntent {
        val i = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (alertId != null) i.putExtra(MainActivity.EXTRA_ALERT, alertId)
        return PendingIntent.getActivity(ctx, req, i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun post(ctx: Context, tag: String?, id: Int, b: NotificationCompat.Builder) {
        val nmc = NotificationManagerCompat.from(ctx)
        if (!nmc.areNotificationsEnabled()) return
        try {
            nmc.notify(tag, id, b.build())
        } catch (_: SecurityException) {
        }
    }

    /** A short note from the relay ("something at home needs a look"); tap = the Notifications page. */
    fun relay(ctx: Context, cfg: Config, m: NtfyMessage) {
        val nid = m.id.hashCode()
        val text = m.message.orEmpty()
        post(ctx, RELAY_TAG, nid, NotificationCompat.Builder(ctx, channelFor(cfg, m.priority))
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle(m.title?.takeIf { it.isNotBlank() } ?: "Home")
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setWhen(if (m.time > 0) m.time * 1000 else System.currentTimeMillis())
            .setShowWhen(true)
            .setAutoCancel(true)
            .setPriority(if (m.priority >= 4) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(openApp(ctx, nid, m.id)))
    }

    /**
     * Several messages that arrived while the phone wasn't listening: one notification
     * instead of a burst. Sound by the highest priority among them (quiet hours apply).
     * Tap: the Notifications page (from home, at the newest of them).
     */
    fun summary(ctx: Context, cfg: Config, id: Int, msgs: List<NtfyMessage>, fromRelay: Boolean) {
        val newest = msgs.maxBy { it.time }
        val top = msgs.maxOf { it.priority }
        val tap = openApp(ctx, id, newest.id)
        post(ctx, if (fromRelay) RELAY_TAG else null, id, NotificationCompat.Builder(ctx, channelFor(cfg, top))
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle("${msgs.size} alerts while you were away")
            .setContentText(if (fromRelay) "Connect the VPN for details." else "Tap to see them.")
            .setWhen(newest.time * 1000)
            .setShowWhen(true)
            .setAutoCancel(true)
            .setPriority(if (top >= 4) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(tap))
    }

    /** Home's heartbeat stopped arriving on the relay (the phone itself is online). */
    fun homeSilent(ctx: Context, cfg: Config, id: Int, minutes: Long) {
        post(ctx, null, id, NotificationCompat.Builder(ctx, channelFor(cfg, 4))
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle("Home hasn't checked in")
            .setContentText("Nothing from home for $minutes min: its power, internet or the Mac mini may be down.")
            .setStyle(NotificationCompat.BigTextStyle().bigText(
                "Nothing from home for $minutes min: its power, internet or the Mac mini may be down. " +
                    "Alerts can't reach you until it's back."))
            .setOnlyAlertOnce(true)
            .setAutoCancel(true)
            .setContentIntent(openApp(ctx, id)))
    }

    /** The heartbeat is back after a "hasn't checked in"; replaces it, silently. */
    fun homeBack(ctx: Context, id: Int) {
        post(ctx, null, id, NotificationCompat.Builder(ctx, CH_INFO)
            .setSmallIcon(R.drawable.ic_house)
            .setContentTitle("Home is checking in again")
            .setSilent(true)
            .setAutoCancel(true)
            .setTimeoutAfter(3_600_000))
    }

    /** Home's full messages are flowing again: the relay's short notes are redundant. */
    fun cancelRelay(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.activeNotifications.filter { it.tag == RELAY_TAG }.forEach { nm.cancel(it.tag, it.id) }
    }

    fun cancel(ctx: Context, id: Int) = NotificationManagerCompat.from(ctx).cancel(id)
}
