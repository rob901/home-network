package io.github.rob901.homenet

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Everything the app needs to reach home. Defaults are the public names from
 * the repo; the logins are set on the phone (make android-setup, or typed in).
 */
@Serializable
data class Config(
    val ntfyUrl: String = "http://ntfy.home.arpa",
    val ntfyUser: String = "phone",
    val ntfyPassword: String = "",
    val topics: String = "homenet-alerts,homenet-info",
    val grafanaUrl: String = "http://grafana.home.arpa",
    val grafanaToken: String = "",
    val dashboardUid: String = "homenet-home",
    // Wi-Fi dashboard server on admin-services (the app's Home, Connections, ...).
    val wifiUrl: String = "http://admin-services.home.arpa:8080",
    val wifiToken: String = "",
    val alertsOn: Boolean = true,
    // Public relay (ntfy.sh) for away from home, off the VPN: short "connect the
    // VPN" notes and home's heartbeat. The topic is random and private; it comes
    // from make android-setup. Empty = no relay (quiet while away, as before).
    val relayUrl: String = "https://ntfy.sh",
    val relayTopic: String = "",
    // Home subnets, comma-separated (e.g. the admin Wi-Fi's 10.x.y.0/24), set by
    // make android-setup from private.yml. Off these the app is "Away". Empty = always home.
    val homeNets: String = "",
    // Quiet hours: minutes after midnight, phone's local time.
    val quietEnabled: Boolean = true,
    val quietStart: Int = 22 * 60,
    val quietEnd: Int = 7 * 60,
    // Lowest ntfy priority that still makes a sound during quiet hours.
    val nightMinPriority: Int = 5,
) {
    val alertsReady get() = ntfyUrl.isNotBlank() && ntfyUser.isNotBlank() && ntfyPassword.isNotBlank()
    val statusReady get() = grafanaUrl.isNotBlank() && grafanaToken.isNotBlank()
}

private val Context.store: DataStore<Preferences> by preferencesDataStore("homenet")

object ConfigStore {
    private val CONFIG = stringPreferencesKey("config")      // encrypted JSON
    private val LAST_ID = stringPreferencesKey("last_id")    // last ntfy message seen
    private val LAST_RELAY_ID = stringPreferencesKey("last_relay_id")  // same, on the relay
    private val AWAY_SINCE = stringPreferencesKey("away_since")        // unix s; empty = home
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    fun flow(ctx: Context): Flow<Config> = ctx.store.data.map { decode(it[CONFIG]) }

    suspend fun load(ctx: Context): Config = flow(ctx).first()

    suspend fun save(ctx: Context, cfg: Config) {
        val enc = SecretBox.encrypt(json.encodeToString(Config.serializer(), cfg))
        ctx.store.edit { it[CONFIG] = enc }
    }

    suspend fun lastId(ctx: Context): String = ctx.store.data.first()[LAST_ID] ?: ""

    suspend fun setLastId(ctx: Context, id: String) {
        ctx.store.edit { it[LAST_ID] = id }
    }

    suspend fun lastRelayId(ctx: Context): String = ctx.store.data.first()[LAST_RELAY_ID] ?: ""

    suspend fun setLastRelayId(ctx: Context, id: String) {
        ctx.store.edit { it[LAST_RELAY_ID] = id }
    }

    /** When the phone left home (0 = at home): relay notes from before that were already seen in full. */
    suspend fun awaySince(ctx: Context): Long = ctx.store.data.first()[AWAY_SINCE]?.toLongOrNull() ?: 0L

    suspend fun setAwaySince(ctx: Context, s: Long) {
        ctx.store.edit { if (s > 0) it[AWAY_SINCE] = s.toString() else it.remove(AWAY_SINCE) }
    }

    private fun decode(s: String?): Config =
        if (s.isNullOrEmpty()) Config()
        else runCatching { json.decodeFromString(Config.serializer(), SecretBox.decrypt(s)) }
            .getOrDefault(Config())
}

/** AES-GCM with a key kept in the Android Keystore; the key cannot be exported. */
object SecretBox {
    private const val ALIAS = "homenet-config"
    private const val TRANSFORM = "AES/GCM/NoPadding"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return gen.generateKey()
    }

    fun encrypt(plain: String): String {
        val c = Cipher.getInstance(TRANSFORM)
        c.init(Cipher.ENCRYPT_MODE, key())
        return Base64.encodeToString(c.iv + c.doFinal(plain.toByteArray()), Base64.NO_WRAP)
    }

    fun decrypt(enc: String): String {
        val b = Base64.decode(enc, Base64.NO_WRAP)
        val c = Cipher.getInstance(TRANSFORM)
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12))
        return String(c.doFinal(b, 12, b.size - 12))
    }
}
