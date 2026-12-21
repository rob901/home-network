package io.github.rob901.homenet

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color

/**
 * The Wi-Fi dashboard's warm palette (tools/wifi-web/index.html), plus a dark
 * version. Chart colours are validated (dataviz validator): AP1-4 (all pairs)
 * and download/upload pass CVD, normal-vision and contrast checks on each
 * surface. Dark AP1 was re-stepped slightly so a fourth colour fits. Any
 * further AP (AP5+) is drawn in the secondary ink, dashed, and always named.
 */
data class Palette(
    val page: Color, val surface: Color, val ink: Color, val ink2: Color,
    val grid: Color, val axis: Color, val tipBg: Color, val onDark: Color,
    val ap: List<Color>, val down: Color, val up: Color,
    val good: Color, val warning: Color, val serious: Color, val critical: Color,
    val dark: Boolean,
) {
    /** Colour for an AP by name (ap1..ap4); null = not one of the four (draw neutral + dashed). */
    fun apColor(name: String?): Color? = when (name?.lowercase()) {
        "ap1" -> ap[0]
        "ap2" -> ap[1]
        "ap3" -> ap[2]
        "ap4" -> ap[3]
        else -> null
    }
}

val LightPalette = Palette(
    page = Color(0xFFF2E8D8), surface = Color(0xFFFBF6EC), ink = Color(0xFF3B2F24), ink2 = Color(0xFF76644F),
    grid = Color(0xFFE6DAC6), axis = Color(0xFFC9B79C), tipBg = Color(0xFFFFFAF2), onDark = Color(0xFFFFFAF2),
    ap = listOf(Color(0xFF2D5296), Color(0xFFB4532A), Color(0xFF0B9488), Color(0xFF9D57DE)),
    down = Color(0xFF5B3A9E), up = Color(0xFFC2477A),
    good = Color(0xFF3F7A34), warning = Color(0xFFD8A21E), serious = Color(0xFFE39A5A), critical = Color(0xFFA93A30),
    dark = false,
)

val DarkPalette = Palette(
    page = Color(0xFF1E1813), surface = Color(0xFF2A221B), ink = Color(0xFFF2E8D8), ink2 = Color(0xFFBFAE96),
    grid = Color(0xFF3A3027), axis = Color(0xFF5C4C3D), tipBg = Color(0xFF352B22), onDark = Color(0xFFFFFAF2),
    ap = listOf(Color(0xFF617DE6), Color(0xFFD0784C), Color(0xFF1FA597), Color(0xFFB636A2)),
    down = Color(0xFF9B7FDC), up = Color(0xFFD9567F),
    good = Color(0xFF3F7A34), warning = Color(0xFFD8A21E), serious = Color(0xFFE39A5A), critical = Color(0xFFA93A30),
    dark = true,
)

val LocalPalette = staticCompositionLocalOf { LightPalette }

@Composable
fun HomenetTheme(content: @Composable () -> Unit) {
    val p = if (isSystemInDarkTheme()) DarkPalette else LightPalette
    val base = if (p.dark) darkColorScheme() else lightColorScheme()
    val scheme = base.copy(
        primary = p.ink, onPrimary = p.page,
        background = p.page, onBackground = p.ink,
        surface = p.surface, onSurface = p.ink,
        surfaceVariant = p.grid, onSurfaceVariant = p.ink2,
        surfaceContainer = p.surface, surfaceContainerLow = p.page, surfaceContainerHigh = p.surface,
        outline = p.axis, outlineVariant = p.grid,
        secondaryContainer = p.grid, onSecondaryContainer = p.ink,
        error = p.critical,
    )
    CompositionLocalProvider(LocalPalette provides p) {
        MaterialTheme(colorScheme = scheme, content = content)
    }
}
