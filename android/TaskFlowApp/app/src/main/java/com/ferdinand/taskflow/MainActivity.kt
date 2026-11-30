package com.ferdinand.taskflow

import android.Manifest
import android.app.AlarmManager
import android.app.DatePickerDialog
import android.app.TimePickerDialog
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.Editable
import android.text.TextWatcher
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.RadioGroup
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import com.ferdinand.taskflow.data.Task
import com.ferdinand.taskflow.data.TaskDatabaseHelper
import com.ferdinand.taskflow.receiver.AlarmScheduler
import com.ferdinand.taskflow.receiver.ReminderReceiver
import com.ferdinand.taskflow.sync.TaskSyncManager
import com.ferdinand.taskflow.ui.TaskAdapter
import com.google.android.material.bottomsheet.BottomSheetDialog
import com.google.android.material.floatingactionbutton.ExtendedFloatingActionButton
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

class MainActivity : AppCompatActivity() {

    private lateinit var db: TaskDatabaseHelper
    private lateinit var adapter: TaskAdapter

    // Top Bar & Header
    private lateinit var tvServerStatus: TextView
    private lateinit var btnSync: ImageButton
    private lateinit var btnSettings: ImageButton
    private lateinit var tvGreetingTitle: TextView
    private lateinit var tvGreetingMessage: TextView
    private lateinit var tvTaskCountBadge: TextView
    private lateinit var tvLastSyncTime: TextView

    // Filters & Search
    private lateinit var etSearch: EditText
    private lateinit var btnFilterAll: Button
    private lateinit var btnFilterToday: Button
    private lateinit var btnFilterPending: Button
    private lateinit var btnFilterCompleted: Button

    // List & State
    private lateinit var swipeRefresh: SwipeRefreshLayout
    private lateinit var rvTasks: RecyclerView
    private lateinit var layoutEmpty: LinearLayout
    private lateinit var fabAddTask: ExtendedFloatingActionButton

    private var currentFilter = "ALL"
    private var currentSearch = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
            )
        }
        setContentView(R.layout.activity_main)

        db = TaskDatabaseHelper(this)

        // Insets handling: Prevent status bar & gesture navigation collision
        val mainLayout = findViewById<View>(R.id.mainLayout)
        ViewCompat.setOnApplyWindowInsetsListener(mainLayout) { view, insets ->
            val statusBar = insets.getInsets(WindowInsetsCompat.Type.statusBars())
            val navBar = insets.getInsets(WindowInsetsCompat.Type.navigationBars())
            view.setPadding(0, statusBar.top, 0, navBar.bottom)
            insets
        }

        initViews()
        setupRecyclerView()
        setupListeners()
        requestPermissionsIfNeeded()

        // Muat data lokal offline terlebih dahulu (0ms latency)
        loadTasksFromLocal()

        // Otomatis sinkronkan dengan laptop di latar belakang jika laptop sedang menyala
        performSync(silent = true)
    }

    override fun onResume() {
        super.onResume()
        loadTasksFromLocal()
    }

    private fun initViews() {
        tvServerStatus = findViewById(R.id.tvServerStatus)
        btnSync = findViewById(R.id.btnSync)
        btnSettings = findViewById(R.id.btnSettings)

        tvGreetingTitle = findViewById(R.id.tvGreetingTitle)
        tvGreetingMessage = findViewById(R.id.tvGreetingMessage)
        tvTaskCountBadge = findViewById(R.id.tvTaskCountBadge)
        tvLastSyncTime = findViewById(R.id.tvLastSyncTime)

        etSearch = findViewById(R.id.etSearch)
        btnFilterAll = findViewById(R.id.btnFilterAll)
        btnFilterToday = findViewById(R.id.btnFilterToday)
        btnFilterPending = findViewById(R.id.btnFilterPending)
        btnFilterCompleted = findViewById(R.id.btnFilterCompleted)

        swipeRefresh = findViewById(R.id.swipeRefresh)
        rvTasks = findViewById(R.id.rvTasks)
        layoutEmpty = findViewById(R.id.layoutEmpty)
        fabAddTask = findViewById(R.id.fabAddTask)
    }

    private fun setupRecyclerView() {
        adapter = TaskAdapter(
            tasks = emptyList(),
            onTaskToggle = { task, isCompleted ->
                db.markTaskComplete(task.id, isCompleted)
                if (isCompleted) {
                    AlarmScheduler.cancelTaskAlarms(this, task.id)
                } else {
                    AlarmScheduler.scheduleTaskAlarms(this, task.copy(status = "pending"))
                }
                loadTasksFromLocal()
                // Dorong status ke server di latar belakang jika online
                TaskSyncManager.syncQuick(this)
            },
            onTaskDelete = { task ->
                db.deleteTask(task.id)
                AlarmScheduler.cancelTaskAlarms(this, task.id)
                loadTasksFromLocal()
                TaskSyncManager.syncQuick(this)
                Toast.makeText(this, "Tugas berhasil dihapus 🗑️", Toast.LENGTH_SHORT).show()
            },
            onTaskSnooze = { task, minutes ->
                AlarmScheduler.scheduleSnooze(this, task.id, task.title, task.keperluan, minutes)
                Toast.makeText(this, "Pengingat ditunda $minutes menit ya sayang~ ⏳", Toast.LENGTH_SHORT).show()
            }
        )

        rvTasks.layoutManager = LinearLayoutManager(this)
        rvTasks.adapter = adapter
    }

    private fun setupListeners() {
        swipeRefresh.setColorSchemeResources(R.color.mahiru_rose, R.color.mahiru_amber)
        swipeRefresh.setOnRefreshListener {
            performSync(silent = false)
        }

        btnSync.setOnClickListener {
            performSync(silent = false)
        }

        btnSettings.setOnClickListener {
            showSettingsDialog()
        }

        fabAddTask.setOnClickListener {
            showAddTaskDialog()
        }

        // Search text watcher
        etSearch.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                currentSearch = s?.toString()?.trim() ?: ""
                loadTasksFromLocal()
            }
            override fun afterTextChanged(s: Editable?) {}
        })

        // Filter button clicks
        btnFilterAll.setOnClickListener { setFilter("ALL") }
        btnFilterToday.setOnClickListener { setFilter("TODAY") }
        btnFilterPending.setOnClickListener { setFilter("PENDING") }
        btnFilterCompleted.setOnClickListener { setFilter("COMPLETED") }
    }

    private fun setFilter(filter: String) {
        currentFilter = filter
        btnFilterAll.apply {
            val isSelected = filter == "ALL"
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.border_soft_rose else R.color.card_warm_white))
            setTextColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.mahiru_rose else R.color.text_secondary))
        }
        btnFilterToday.apply {
            val isSelected = filter == "TODAY"
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.border_soft_rose else R.color.card_warm_white))
            setTextColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.mahiru_rose else R.color.text_secondary))
        }
        btnFilterPending.apply {
            val isSelected = filter == "PENDING"
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.border_soft_rose else R.color.card_warm_white))
            setTextColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.mahiru_rose else R.color.text_secondary))
        }
        btnFilterCompleted.apply {
            val isSelected = filter == "COMPLETED"
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.border_soft_rose else R.color.card_warm_white))
            setTextColor(ContextCompat.getColor(this@MainActivity, if (isSelected) R.color.mahiru_rose else R.color.text_secondary))
        }

        loadTasksFromLocal()
    }

    private fun loadTasksFromLocal() {
        val tasks = db.getAllTasks(currentFilter, currentSearch)
        adapter.updateData(tasks)

        if (tasks.isEmpty()) {
            layoutEmpty.visibility = View.VISIBLE
            rvTasks.visibility = View.GONE
        } else {
            layoutEmpty.visibility = View.GONE
            rvTasks.visibility = View.VISIBLE
        }

        // Update stats & companion message
        val allTasks = db.getAllTasks("ALL", "")
        val pendingCount = allTasks.count { !it.isCompleted() }

        tvTaskCountBadge.text = "$pendingCount Aktif"
        if (pendingCount > 0) {
            tvGreetingMessage.text = "Ada $pendingCount tugas yang menanti Ferdinand-kun. Semangat, Mahiru temani ya! 💕"
        } else {
            tvGreetingMessage.text = "Semua tugas beres! Hebat sekali Ferdinand-kun, santai sejenak yuk~ ☕🌸"
        }

        val lastSyncTs = db.getSetting("last_sync_timestamp", "0").toLongOrNull() ?: 0L
        if (lastSyncTs > 0) {
            val timeStr = SimpleDateFormat("HH:mm 'WIB', dd MMM", Locale.forLanguageTag("id-ID")).format(Date(lastSyncTs))
            tvLastSyncTime.text = "Terakhir sinkron: $timeStr"
        } else {
            tvLastSyncTime.text = "Belum pernah sinkronisasi ke laptop"
        }
    }

    private fun performSync(silent: Boolean = false) {
        swipeRefresh.isRefreshing = true
        tvServerStatus.text = "🔄 Sync..."
        tvServerStatus.setTextColor(ContextCompat.getColor(this, R.color.status_syncing))

        TaskSyncManager.sync(this) { success, message, count ->
            swipeRefresh.isRefreshing = false
            if (success) {
                tvServerStatus.text = "🟢 Laptop Online"
                tvServerStatus.setTextColor(ContextCompat.getColor(this, R.color.status_online))
                if (!silent) {
                    Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
                }
            } else {
                tvServerStatus.text = "⚪ Offline (HP)"
                tvServerStatus.setTextColor(ContextCompat.getColor(this, R.color.status_offline))
                if (!silent) {
                    Toast.makeText(this, "Laptop offline: Data tersimpan aman di HP 📱", Toast.LENGTH_SHORT).show()
                }
            }
            loadTasksFromLocal()
        }
    }

    private fun showAddTaskDialog() {
        val dialog = BottomSheetDialog(this)
        val view = layoutInflater.inflate(R.layout.dialog_add_task, null)
        dialog.setContentView(view)

        val etTitle = view.findViewById<EditText>(R.id.etTitle)
        val etKeperluan = view.findViewById<EditText>(R.id.etKeperluan)
        val btnPickDate = view.findViewById<Button>(R.id.btnPickDate)
        val btnPickTime = view.findViewById<Button>(R.id.btnPickTime)
        val tvSelectedDateTime = view.findViewById<TextView>(R.id.tvSelectedDateTime)
        val rgPriority = view.findViewById<RadioGroup>(R.id.rgPriority)
        val btnCancel = view.findViewById<Button>(R.id.btnCancel)
        val btnSaveTask = view.findViewById<Button>(R.id.btnSaveTask)

        val cal = Calendar.getInstance()
        cal.add(Calendar.HOUR_OF_DAY, 2) // Default 2 jam ke depan

        val updateDateTimeLabel = {
            val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm", Locale.getDefault())
            val displaySdf = SimpleDateFormat("EEE, dd MMM yyyy • HH:mm", Locale.forLanguageTag("id-ID"))
            tvSelectedDateTime.text = displaySdf.format(cal.time)
            tvSelectedDateTime.tag = sdf.format(cal.time)
        }
        updateDateTimeLabel()

        btnPickDate.setOnClickListener {
            DatePickerDialog(this, { _, year, month, day ->
                cal.set(Calendar.YEAR, year)
                cal.set(Calendar.MONTH, month)
                cal.set(Calendar.DAY_OF_MONTH, day)
                updateDateTimeLabel()
            }, cal.get(Calendar.YEAR), cal.get(Calendar.MONTH), cal.get(Calendar.DAY_OF_MONTH)).show()
        }

        btnPickTime.setOnClickListener {
            TimePickerDialog(this, { _, hour, minute ->
                cal.set(Calendar.HOUR_OF_DAY, hour)
                cal.set(Calendar.MINUTE, minute)
                updateDateTimeLabel()
            }, cal.get(Calendar.HOUR_OF_DAY), cal.get(Calendar.MINUTE), true).show()
        }

        btnCancel.setOnClickListener {
            dialog.dismiss()
        }

        btnSaveTask.setOnClickListener {
            val title = etTitle.text.toString().trim()
            if (title.isEmpty()) {
                etTitle.error = "Judul tugas tidak boleh kosong ya sayang!"
                return@setOnClickListener
            }

            val keperluan = etKeperluan.text.toString().trim()
            val dueDateStr = (tvSelectedDateTime.tag as? String) ?: ""

            val priority = when (rgPriority.checkedRadioButtonId) {
                R.id.rbP1 -> 1
                R.id.rbP2 -> 2
                R.id.rbP3 -> 3
                R.id.rbP4 -> 4
                else -> 2
            }

            val newTask = Task(
                title = title,
                keperluan = keperluan,
                theme = "Kuliah",
                priority = priority,
                dueDate = dueDateStr,
                status = "pending",
                syncStatus = Task.SYNC_STATUS_PENDING_INSERT
            )

            val newId = db.insertLocalTask(newTask)
            if (newId > 0) {
                val createdTask = newTask.copy(id = newId.toInt())
                // Daftarkan exact alarm ke AlarmManager
                AlarmScheduler.scheduleTaskAlarms(this, createdTask)

                loadTasksFromLocal()
                dialog.dismiss()
                Toast.makeText(this, "Tugas berhasil disimpan di HP! 🌸", Toast.LENGTH_SHORT).show()

                // Coba dorong ke laptop secara instan jika laptop aktif
                TaskSyncManager.syncQuick(this)
            } else {
                Toast.makeText(this, "Gagal menyimpan tugas ke database lokal.", Toast.LENGTH_SHORT).show()
            }
        }

        dialog.show()
    }

    private fun showSettingsDialog() {
        val dialog = BottomSheetDialog(this)
        val view = layoutInflater.inflate(R.layout.dialog_settings, null)
        dialog.setContentView(view)

        val etServerUrl = view.findViewById<EditText>(R.id.etServerUrl)
        val btnPresetDomain = view.findViewById<Button>(R.id.btnPresetTailscaleDomain)
        val btnPresetIp = view.findViewById<Button>(R.id.btnPresetTailscaleIp)
        val btnTestNotification = view.findViewById<Button>(R.id.btnTestNotification)
        val btnCancel = view.findViewById<Button>(R.id.btnCancelSettings)
        val btnSave = view.findViewById<Button>(R.id.btnSaveSettings)

        etServerUrl.setText(TaskSyncManager.getServerUrl(this))

        btnPresetDomain.setOnClickListener {
            etServerUrl.setText(TaskSyncManager.DEFAULT_SERVER_URL)
        }

        btnPresetIp.setOnClickListener {
            etServerUrl.setText(TaskSyncManager.FALLBACK_SERVER_URL)
        }

        val btnTestNotificationP2 = view.findViewById<Button>(R.id.btnTestNotificationP2)

        btnTestNotification.setOnClickListener {
            // Trigger test alarm notification via ReminderReceiver (P1 Sulit & Mendesak)
            val testIntent = Intent(this, ReminderReceiver::class.java).apply {
                action = ReminderReceiver.ACTION_REMINDER_ALARM
                putExtra("task_id", 99991)
                putExtra("task_title", "Laporan Praktikum Sistem Tertanam")
                putExtra("task_keperluan", "Pengumpulan modul akhir ke dosen pengampu")
                putExtra("task_theme", "Kuliah")
                putExtra("task_priority", 1)
                putExtra("task_due_date", SimpleDateFormat("yyyy-MM-dd'T'HH:mm", Locale.getDefault()).format(Date(System.currentTimeMillis() + 45 * 60 * 1000L)))
                putExtra("task_notes", "Pastikan format PDF sesuai template resmi.")
                putExtra("alert_prefix", "KRITIS • 45 Menit Lagi!")
                putExtra("stage_code", 1)
            }
            sendBroadcast(testIntent)
            Toast.makeText(this, "Pop-up uji coba P1 dikirim! Periksa layar kamu ⚡", Toast.LENGTH_SHORT).show()
        }

        btnTestNotificationP2.setOnClickListener {
            // Trigger test alarm notification via ReminderReceiver (P2 Prioritas Tinggi)
            val testIntent = Intent(this, ReminderReceiver::class.java).apply {
                action = ReminderReceiver.ACTION_REMINDER_ALARM
                putExtra("task_id", 99992)
                putExtra("task_title", "Review Materi Algoritma & Struktur Data")
                putExtra("task_keperluan", "Persiapan kuis mingguan bersama tim")
                putExtra("task_theme", "Kuliah")
                putExtra("task_priority", 2)
                putExtra("task_due_date", SimpleDateFormat("yyyy-MM-dd'T'HH:mm", Locale.getDefault()).format(Date(System.currentTimeMillis() + 2 * 3600 * 1000L)))
                putExtra("task_notes", "Bahas latihan graf & binary search tree.")
                putExtra("alert_prefix", "Tinggal 2 Jam Lagi!")
                putExtra("stage_code", 1)
            }
            sendBroadcast(testIntent)
            Toast.makeText(this, "Pop-up uji coba P2 dikirim! Periksa layar kamu 🌸", Toast.LENGTH_SHORT).show()
        }

        btnCancel.setOnClickListener {
            dialog.dismiss()
        }

        btnSave.setOnClickListener {
            val newUrl = etServerUrl.text.toString().trim()
            if (newUrl.isNotEmpty()) {
                TaskSyncManager.setServerUrl(this, newUrl)
                Toast.makeText(this, "Alamat server diperbarui!", Toast.LENGTH_SHORT).show()
                dialog.dismiss()
                performSync(silent = false)
            }
        }

        dialog.show()
    }

    private fun requestPermissionsIfNeeded() {
        val perms = mutableListOf<String>()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }

        if (perms.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, perms.toTypedArray(), 101)
        }

        // Exact Alarm check for Android 12+ (API 31+)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val alarmManager = getSystemService(Context.ALARM_SERVICE) as AlarmManager
            if (!alarmManager.canScheduleExactAlarms()) {
                val intent = Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM)
                try {
                    startActivity(intent)
                } catch (e: Exception) {
                    // Ignore if device doesn't support intent
                }
            }
        }

        // Overlay permission check (SYSTEM_ALERT_WINDOW) for floating pop-up
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            if (!Settings.canDrawOverlays(this)) {
                try {
                    val overlayIntent = Intent(
                        Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        android.net.Uri.parse("package:$packageName")
                    )
                    startActivity(overlayIntent)
                } catch (e: Exception) {
                    // Fallback to general overlay settings
                    try {
                        startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION))
                    } catch (ex: Exception) {
                        // Ignore
                    }
                }
            }
        }
    }
}

