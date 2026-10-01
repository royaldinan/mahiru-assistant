package com.ferdinand.taskflow

import android.Manifest
import android.annotation.SuppressLint
import android.app.DownloadManager
import android.net.Uri
import android.os.Environment
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.os.Build
import android.os.Bundle
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var swipeRefresh: SwipeRefreshLayout
    private lateinit var layoutError: LinearLayout
    private lateinit var tvErrorTarget: TextView
    private lateinit var progressBar: ProgressBar
    private lateinit var topBar: View
    private lateinit var btnRefresh: ImageButton
    private lateinit var btnSettings: ImageButton
    private lateinit var btnRetry: Button
    private lateinit var btnChangeIp: Button

    private val PREFS_NAME = "TaskFlowPrefs"
    private val KEY_SERVER_URL = "server_url"
    private val DEFAULT_SERVER_URL = "https://ferxan.tailc4e1ca.ts.net"

    private var currentServerUrl: String = ""

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        // Handle WindowInsets: Cegah bentrok Status Bar dan Tombol Navigasi Sistem 3-button Android
        val mainLayout = findViewById<View>(R.id.mainLayout)
        ViewCompat.setOnApplyWindowInsetsListener(mainLayout) { view, insets ->
            val statusBar = insets.getInsets(WindowInsetsCompat.Type.statusBars())
            val navBar = insets.getInsets(WindowInsetsCompat.Type.navigationBars())
            view.setPadding(0, statusBar.top, 0, navBar.bottom)
            insets
        }

        // Initialize UI components
        webView = findViewById(R.id.webView)
        swipeRefresh = findViewById(R.id.swipeRefresh)
        layoutError = findViewById(R.id.layoutError)
        tvErrorTarget = findViewById(R.id.tvErrorTarget)
        progressBar = findViewById(R.id.progressBar)
        topBar = findViewById(R.id.topBar)
        btnRefresh = findViewById(R.id.btnRefresh)
        btnSettings = findViewById(R.id.btnSettings)
        btnRetry = findViewById(R.id.btnRetry)
        btnChangeIp = findViewById(R.id.btnChangeIp)

        // Load saved server URL from SharedPreferences
        val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val saved = prefs.getString(KEY_SERVER_URL, null)
        if (saved == null || saved.contains("127.0.0.1") || saved.contains("localhost") || saved == "http://100.89.31.33:8000" || saved.contains("laptop-f9mtud9o")) {
            currentServerUrl = DEFAULT_SERVER_URL
            prefs.edit().putString(KEY_SERVER_URL, DEFAULT_SERVER_URL).apply()
        } else {
            currentServerUrl = saved
        }

        // Request Audio & Notification permissions
        val permsToRequest = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            permsToRequest.add(Manifest.permission.RECORD_AUDIO)
            permsToRequest.add(Manifest.permission.MODIFY_AUDIO_SETTINGS)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                permsToRequest.add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        if (permsToRequest.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, permsToRequest.toTypedArray(), 101)
        }

        setupWebView()
        setupListeners()
        setupBackNavigation()

        // Load initial page
        loadCurrentUrl()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        val settings: WebSettings = webView.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        settings.loadWithOverviewMode = true
        settings.useWideViewPort = true
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
        settings.mediaPlaybackRequiresUserGesture = false

        webView.addJavascriptInterface(WebAppInterface(), "Android")

        webView.setDownloadListener { url, userAgent, contentDisposition, mimetype, _ ->
            try {
                val filename = URLUtil.guessFileName(url, contentDisposition, mimetype)
                val request = DownloadManager.Request(Uri.parse(url)).apply {
                    setMimeType(mimetype)
                    val cookies = CookieManager.getInstance().getCookie(url)
                    if (!cookies.isNullOrEmpty()) {
                        addRequestHeader("cookie", cookies)
                    }
                    addRequestHeader("User-Agent", userAgent)
                    setDescription("Mengunduh berkas dari Mahiru Assistant...")
                    setTitle(filename)
                    setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename)
                }
                val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                dm.enqueue(request)
                Toast.makeText(applicationContext, "Mengunduh $filename ke folder Download...", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(applicationContext, "Gagal mengunduh: ${e.message}", Toast.LENGTH_SHORT).show()
            }
        }

        webView.webViewClient = object : WebViewClient() {
            override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                super.onPageStarted(view, url, favicon)
                progressBar.visibility = View.VISIBLE
                layoutError.visibility = View.GONE
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                progressBar.visibility = View.GONE
                swipeRefresh.isRefreshing = false
                // Hilangkan topBar native jika WebView berhasil dimuat agar tidak double-header
                topBar.visibility = View.GONE
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                super.onReceivedError(view, request, error)
                if (request?.isForMainFrame == true) {
                    progressBar.visibility = View.GONE
                    swipeRefresh.isRefreshing = false
                    layoutError.visibility = View.VISIBLE
                    topBar.visibility = View.VISIBLE
                    tvErrorTarget.text = "Target: $currentServerUrl"
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                request?.grant(request.resources)
            }

            override fun onProgressChanged(view: WebView?, newProgress: Int) {
                if (newProgress < 100) {
                    progressBar.visibility = View.VISIBLE
                    progressBar.progress = newProgress
                } else {
                    progressBar.visibility = View.GONE
                }
            }
        }
    }

    inner class WebAppInterface {
        @JavascriptInterface
        fun changeIp() {
            runOnUiThread {
                showChangeIpDialog()
            }
        }

        @JavascriptInterface
        fun syncReminders(jsonTasks: String) {
            try {
                val array = org.json.JSONArray(jsonTasks)
                val alarmManager = getSystemService(Context.ALARM_SERVICE) as AlarmManager
                val sdf = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm", java.util.Locale.getDefault())
                val now = System.currentTimeMillis()

                for (i in 0 until array.length()) {
                    val item = array.getJSONObject(i)
                    if (item.optString("status") == "completed") continue

                    val id = item.optInt("id", 0)
                    val title = item.optString("title", "")
                    val keperluan = item.optString("keperluan", "")
                    val dueDateStr = item.optString("due_date", "")

                    val cleanDate = if (dueDateStr.length >= 16) dueDateStr.substring(0, 16) else ""
                    val parsedDate = try { sdf.parse(cleanDate) } catch (e: Exception) { null }
                    if (parsedDate != null) {
                        val dueTime = parsedDate.time
                        
                        // Daftarkan alarm bertahap: H-24, H-3, H-1, dan Tepat Deadline
                        val alarmOffsets = listOf(
                            Pair(0L, "🚨 DEADLINE SEKARANG!"),
                            Pair(3600 * 1000L, "⚠️ 1 Jam lagi deadline!"),
                            Pair(3 * 3600 * 1000L, "⏰ 3 Jam lagi deadline!"),
                            Pair(24 * 3600 * 1000L, "📅 Besok deadline!")
                        )
                        
                        for ((offset, alertPrefix) in alarmOffsets) {
                            val triggerTime = dueTime - offset
                            if (triggerTime > now) {
                                val reqCode = (id * 100) + (offset / (3600 * 1000L)).toInt()
                                val intent = Intent(this@MainActivity, ReminderReceiver::class.java).apply {
                                    action = "com.ferdinand.taskflow.REMINDER_ALARM"
                                    putExtra("task_id", id)
                                    putExtra("task_title", "$alertPrefix $title")
                                    putExtra("task_keperluan", keperluan)
                                }
                                val pending = PendingIntent.getBroadcast(
                                    this@MainActivity,
                                    reqCode,
                                    intent,
                                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                                )
                                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                                    alarmManager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerTime, pending)
                                } else {
                                    alarmManager.setExact(AlarmManager.RTC_WAKEUP, triggerTime, pending)
                                }
                            }
                        }
                    }
                }
            } catch (e: Exception) {
                e.printStackTrace()
            }
        }
    }

    private fun setupListeners() {
        swipeRefresh.setColorSchemeResources(R.color.indigo_600, R.color.emerald_500)
        swipeRefresh.setOnRefreshListener {
            loadCurrentUrl()
        }

        btnRefresh.setOnClickListener {
            loadCurrentUrl()
        }

        btnSettings.setOnClickListener {
            showChangeIpDialog()
        }

        btnRetry.setOnClickListener {
            loadCurrentUrl()
        }

        btnChangeIp.setOnClickListener {
            showChangeIpDialog()
        }
    }

    private fun setupBackNavigation() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }

    private fun loadCurrentUrl() {
        layoutError.visibility = View.GONE
        webView.loadUrl(currentServerUrl)
    }

    fun showChangeIpDialog() {
        val input = EditText(this).apply {
            setText(currentServerUrl)
            setSelection(text.length)
            hint = "https://ferxan.tailc4e1ca.ts.net"
            setPadding(48, 32, 48, 32)
        }

        AlertDialog.Builder(this)
            .setTitle("Ubah Alamat Server")
            .setMessage("Rekomendasi (HTTPS & Mic Aktif Otomatis):\nhttps://ferxan.tailc4e1ca.ts.net\n\nAtau Tailscale IP Langsung:\nhttp://100.89.31.33:8000\nWi-Fi Lokal: http://192.168.0.106:8000")
            .setView(input)
            .setPositiveButton("Simpan & Hubungkan") { _, _ ->
                var newUrl = input.text.toString().trim()
                if (newUrl.isNotEmpty()) {
                    if (!newUrl.startsWith("http://") && !newUrl.startsWith("https://")) {
                        newUrl = "http://$newUrl"
                    }
                    currentServerUrl = newUrl
                    val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    prefs.edit().putString(KEY_SERVER_URL, currentServerUrl).apply()

                    Toast.makeText(this, "Alamat disimpan: $currentServerUrl", Toast.LENGTH_SHORT).show()
                    loadCurrentUrl()
                }
            }
            .setNeutralButton("Reset ke Laptop") { _, _ ->
                currentServerUrl = DEFAULT_SERVER_URL
                val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                prefs.edit().putString(KEY_SERVER_URL, currentServerUrl).apply()
                Toast.makeText(this, "Alamat di-reset ke Laptop: $currentServerUrl", Toast.LENGTH_SHORT).show()
                loadCurrentUrl()
            }
            .setNegativeButton("Batal", null)
            .show()
    }
}
