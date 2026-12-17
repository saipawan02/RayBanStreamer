package com.glassesstream

import android.app.Activity
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.content.ContextCompat

/** Shared navigation and header for every app destination. */
class AppSidebar(
    private val activity: Activity,
    content: View,
    current: Destination,
    private val navigate: (Destination) -> Unit,
) {
    enum class Destination(val label: String, val icon: Int) {
        HOME("Home", R.drawable.ic_nav_home),
        CONTROL_ROOM("Control Room", R.drawable.ic_nav_control),
        SETTINGS("Settings", R.drawable.ic_nav_settings),
    }

    val root = FrameLayout(activity)
    private val scrim = View(activity)
    private val drawer = LinearLayout(activity)
    private val title = TextView(activity)
    private val rows = mutableMapOf<Destination, LinearLayout>()
    val isOpen: Boolean get() = drawer.visibility == View.VISIBLE

    init {
        val shell = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(color(R.color.background))
        }
        shell.addView(topBar())
        shell.addView(content, LinearLayout.LayoutParams(-1, 0, 1f))
        root.addView(shell, FrameLayout.LayoutParams(-1, -1))

        scrim.setBackgroundColor(0x990E3035.toInt())
        scrim.visibility = View.GONE
        scrim.setOnClickListener { close() }
        root.addView(scrim, FrameLayout.LayoutParams(-1, -1))

        drawer.orientation = LinearLayout.VERTICAL
        drawer.setPadding(dp(20), dp(24), dp(20), dp(20))
        drawer.setBackgroundColor(color(R.color.primary))
        drawer.elevation = dp(18).toFloat()
        drawer.visibility = View.GONE
        val width = minOf(dp(320), (activity.resources.displayMetrics.widthPixels * .84f).toInt())
        root.addView(drawer, FrameLayout.LayoutParams(width, -1, Gravity.START))
        drawer.addView(profileHeader())
        drawer.addView(divider(), LinearLayout.LayoutParams(-1, dp(1)).apply {
            topMargin = dp(28)
            bottomMargin = dp(22)
        })
        Destination.entries.forEach { destination ->
            val row = navigationRow(destination)
            rows[destination] = row
            drawer.addView(row, LinearLayout.LayoutParams(-1, dp(58)).apply {
                bottomMargin = dp(8)
            })
        }
        drawer.addView(View(activity), LinearLayout.LayoutParams(1, 0, 1f))
        drawer.addView(divider(), LinearLayout.LayoutParams(-1, dp(1)).apply {
            bottomMargin = dp(18)
        })
        drawer.addView(TextView(activity).apply {
            text = "MAKERS LAB  /  GLASSES"
            textSize = 11f
            letterSpacing = .12f
            setTextColor(0xFFB7DAD4.toInt())
            setPadding(dp(14), 0, 0, 0)
        })
        select(current)
    }

    private fun topBar(): View = LinearLayout(activity).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(12), dp(4), dp(20), dp(4))
        setBackgroundColor(color(R.color.primary))
        elevation = dp(3).toFloat()
        addView(ImageView(activity).apply {
            setImageResource(R.drawable.ic_nav_menu)
            imageTintList = ColorStateList.valueOf(0xFF6DE1CF.toInt())
            setPadding(dp(14), dp(14), dp(14), dp(14))
            contentDescription = "Open navigation menu"
            isClickable = true
            isFocusable = true
            setOnClickListener { open() }
        }, LinearLayout.LayoutParams(dp(52), dp(52)))
        addView(title.apply {
            textSize = 21f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(color(R.color.surface))
            setPadding(dp(8), 0, 0, 0)
        })
    }

    private fun profileHeader(): View = LinearLayout(activity).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        addView(TextView(activity).apply {
            text = "ML"
            textSize = 20f
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            setTextColor(color(R.color.primary))
            background = rounded(0xFFB7F3E8.toInt(), dp(28))
        }, LinearLayout.LayoutParams(dp(58), dp(58)))
        addView(LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), 0, 0, 0)
            addView(TextView(activity).apply {
                text = "Makers Lab"
                textSize = 20f
                typeface = Typeface.DEFAULT_BOLD
                setTextColor(color(R.color.surface))
            })
            addView(TextView(activity).apply {
                text = "Glasses Agent"
                textSize = 13f
                setTextColor(0xFFB7DAD4.toInt())
            })
        }, LinearLayout.LayoutParams(0, -2, 1f))
        addView(TextView(activity).apply {
            text = "‹"
            textSize = 36f
            gravity = Gravity.CENTER
            setTextColor(0xFF6DE1CF.toInt())
            contentDescription = "Close navigation menu"
            isClickable = true
            isFocusable = true
            setOnClickListener { close() }
        }, LinearLayout.LayoutParams(dp(40), dp(48)))
    }

    private fun navigationRow(destination: Destination): LinearLayout =
        LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), 0, dp(12), 0)
            isClickable = true
            isFocusable = true
            contentDescription = destination.label
            addView(ImageView(activity).apply {
                setImageResource(destination.icon)
                imageTintList = ColorStateList.valueOf(0xFF6DE1CF.toInt())
                contentDescription = null
            }, LinearLayout.LayoutParams(dp(24), dp(24)))
            addView(TextView(activity).apply {
                text = destination.label
                textSize = 18f
                setTextColor(color(R.color.surface))
                setPadding(dp(20), 0, 0, 0)
            })
            setOnClickListener {
                close()
                navigate(destination)
            }
        }

    fun select(destination: Destination) {
        title.text = destination.label
        rows.forEach { (item, row) ->
            row.background = rounded(
                if (item == destination) 0xFF306A70.toInt() else color(R.color.primary), dp(14)
            )
            row.isSelected = item == destination
        }
    }

    fun open() {
        scrim.visibility = View.VISIBLE
        drawer.visibility = View.VISIBLE
    }

    fun close() {
        drawer.visibility = View.GONE
        scrim.visibility = View.GONE
    }

    private fun divider() = View(activity).apply { setBackgroundColor(0x5579C7BB) }
    private fun rounded(fill: Int, radius: Int) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = radius.toFloat()
    }
    private fun color(resource: Int) = ContextCompat.getColor(activity, resource)
    private fun dp(value: Int) = (value * activity.resources.displayMetrics.density).toInt()
}
