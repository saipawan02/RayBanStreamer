package com.glassesstream

import android.os.Bundle
import android.content.Intent
import android.view.View
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.glassesstream.util.SettingsManager
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

class ControlRoomActivity : AppCompatActivity() {
    private lateinit var webView: WebView
    private lateinit var sidebar: AppSidebar
    private var pageFailed = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val inset = (16 * resources.displayMetrics.density).toInt()
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(inset, inset, inset, 0)
            setBackgroundColor(ContextCompat.getColor(this@ControlRoomActivity, R.color.background))
        }
        val status = TextView(this).apply {
            text = "Loading Control Room…"
            setTextColor(ContextCompat.getColor(this@ControlRoomActivity, R.color.text_secondary))
        }
        layout.addView(status)
        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView, url: String) {
                    if (!pageFailed) status.visibility = View.GONE
                }

                override fun onReceivedError(
                    view: WebView,
                    request: WebResourceRequest,
                    error: WebResourceError
                ) {
                    if (request.isForMainFrame) {
                        pageFailed = true
                        status.text = "Could not reach Control Room. Check the laptop address and connection."
                        status.visibility = View.VISIBLE
                    }
                }
            }
        }
        layout.addView(webView, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
        ))
        sidebar = AppSidebar(this, layout, AppSidebar.Destination.CONTROL_ROOM) { destination ->
            when (destination) {
                AppSidebar.Destination.CONTROL_ROOM -> Unit
                AppSidebar.Destination.HOME, AppSidebar.Destination.SETTINGS -> {
                    startActivity(Intent(this, MainActivity::class.java).apply {
                        addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        putExtra(MainActivity.EXTRA_NAVIGATION, destination.name)
                    })
                    finish()
                }
            }
        }
        setContentView(sidebar.root)

        lifecycleScope.launch {
            val host = SettingsManager(this@ControlRoomActivity).settingsFlow.first()
                .serverHost.trim().removePrefix("http://").removePrefix("https://")
                .substringBefore('/').substringBefore(':')
            if (host.isBlank()) {
                status.text = "Set the laptop address in Settings first."
            } else {
                webView.loadUrl("http://$host:8090/")
            }
        }
    }

    override fun onBackPressed() {
        if (sidebar.isOpen) sidebar.close()
        else if (webView.canGoBack()) webView.goBack()
        else super.onBackPressed()
    }

    override fun onDestroy() {
        webView.destroy()
        super.onDestroy()
    }
}
