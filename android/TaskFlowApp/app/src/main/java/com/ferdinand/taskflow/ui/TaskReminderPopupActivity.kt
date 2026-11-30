package com.ferdinand.taskflow.ui

import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.ferdinand.taskflow.MainActivity
import com.ferdinand.taskflow.R
import com.ferdinand.taskflow.data.Task
import com.ferdinand.taskflow.data.TaskDatabaseHelper
import com.ferdinand.taskflow.receiver.AlarmScheduler
import com.ferdinand.taskflow.sync.TaskSyncManager
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

class TaskReminderPopupActivity : AppCompatActivity() {

    private val executor = Executors.newSingleThreadExecutor()
    private lateinit var db: TaskDatabaseHelper

    private var taskId: Int = 0
    private var stageCode: Int = 0
    private var notificationId: Int = 0
    private var currentTask: Task? = null

    // UI elements
    private lateinit var tvPriorityBadge: TextView
    private lateinit var tvUrgencyBadge: TextView
    private lateinit var tvTaskTitle: TextView
    private lateinit var tvTaskDifficultyDetail: TextView
    private lateinit var tvTaskTimeStatusDetail: TextView
    private lateinit var layoutTaskKeperluan: LinearLayout
    private lateinit var tvTaskKeperluan: TextView
    private lateinit var tvTaskTheme: TextView
    private lateinit var tvTaskDueDate: TextView
    private lateinit var layoutTaskNotes: LinearLayout
    private lateinit var tvTaskNotes: TextView
    private lateinit var tvMahiruVoiceMessage: TextView

    private lateinit var layoutMainActions: LinearLayout
    private lateinit var btnSnooze: TextView
    private lateinit var btnComplete: TextView

    private lateinit var layoutSnoozeOptions: LinearLayout
    private lateinit var tvSnoozeHeader: TextView
    private lateinit var btnSnoozeOpt1: TextView
    private lateinit var btnSnoozeOpt2: TextView
    private lateinit var btnSnoozeOpt3: TextView
    private lateinit var btnCancelSnooze: TextView

    private lateinit var btnClosePopup: TextView
    private lateinit var tvOpenApp: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Wake screen & allow floating display over lockscreen and background apps
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
            )
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        setContentView(R.layout.activity_task_reminder_popup)

        db = TaskDatabaseHelper(this)

        taskId = intent.getIntExtra("task_id", 0)
        stageCode = intent.getIntExtra("stage_code", 0)
        notificationId = if (taskId > 0) (taskId * 10) + stageCode else 99999

        initViews()
        loadTaskData()
        setupListeners()
        triggerHapticFeedback()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        taskId = intent.getIntExtra("task_id", 0)
        stageCode = intent.getIntExtra("stage_code", 0)
        notificationId = if (taskId > 0) (taskId * 10) + stageCode else 99999
        loadTaskData()
        triggerHapticFeedback()
    }

    private fun initViews() {
        tvPriorityBadge = findViewById(R.id.tvPriorityBadge)
        tvUrgencyBadge = findViewById(R.id.tvUrgencyBadge)
        tvTaskTitle = findViewById(R.id.tvTaskTitle)
        tvTaskDifficultyDetail = findViewById(R.id.tvTaskDifficultyDetail)
        tvTaskTimeStatusDetail = findViewById(R.id.tvTaskTimeStatusDetail)
        layoutTaskKeperluan = findViewById(R.id.layoutTaskKeperluan)
        tvTaskKeperluan = findViewById(R.id.tvTaskKeperluan)
        tvTaskTheme = findViewById(R.id.tvTaskTheme)
        tvTaskDueDate = findViewById(R.id.tvTaskDueDate)
        layoutTaskNotes = findViewById(R.id.layoutTaskNotes)
        tvTaskNotes = findViewById(R.id.tvTaskNotes)
        tvMahiruVoiceMessage = findViewById(R.id.tvMahiruVoiceMessage)

        layoutMainActions = findViewById(R.id.layoutMainActions)
        btnSnooze = findViewById(R.id.btnSnooze)
        btnComplete = findViewById(R.id.btnComplete)

        layoutSnoozeOptions = findViewById(R.id.layoutSnoozeOptions)
        tvSnoozeHeader = findViewById(R.id.tvSnoozeHeader)
        btnSnoozeOpt1 = findViewById(R.id.btnSnoozeOpt1)
        btnSnoozeOpt2 = findViewById(R.id.btnSnoozeOpt2)
        btnSnoozeOpt3 = findViewById(R.id.btnSnoozeOpt3)
        btnCancelSnooze = findViewById(R.id.btnCancelSnooze)

        btnClosePopup = findViewById(R.id.btnClosePopup)
        tvOpenApp = findViewById(R.id.tvOpenApp)
    }

    private fun loadTaskData() {
        val loadedTask = if (taskId > 0) db.getTaskById(taskId) else null

        if (loadedTask != null) {
            currentTask = loadedTask
            if (loadedTask.isCompleted()) {
                Toast.makeText(this, "Tugas ini sudah diselesaikan sebelumnya ✨", Toast.LENGTH_SHORT).show()
                finish()
                return
            }
        } else {
            // Fallback to intent extras (e.g. for testing broadcasts)
            val fallbackTitle = intent.getStringExtra("task_title") ?: "Tugas Mandiri"
            val fallbackKeperluan = intent.getStringExtra("task_keperluan") ?: ""
            val fallbackTheme = intent.getStringExtra("task_theme") ?: "Kuliah"
            val fallbackPriority = intent.getIntExtra("task_priority", 2)
            val fallbackDueDate = intent.getStringExtra("task_due_date") ?: SimpleDateFormat("yyyy-MM-dd'T'HH:mm", Locale.getDefault()).format(Date())
            val fallbackNotes = intent.getStringExtra("task_notes") ?: ""

            currentTask = Task(
                id = taskId,
                title = fallbackTitle,
                keperluan = fallbackKeperluan,
                theme = fallbackTheme,
                priority = fallbackPriority,
                dueDate = fallbackDueDate,
                notes = fallbackNotes,
                status = "pending"
            )
        }

        val task = currentTask ?: return
        bindTaskToUI(task)
    }

    private fun bindTaskToUI(task: Task) {
        tvTaskTitle.text = task.title

        // Keperluan (Keterangan Tugas)
        layoutTaskKeperluan.visibility = View.VISIBLE
        tvTaskKeperluan.text = if (task.keperluan.isNotBlank()) task.keperluan else "Tugas mandiri terjadwal"

        // Theme / Kategori
        tvTaskTheme.text = if (task.theme.isNotBlank()) task.theme else "Kuliah"

        // Due Date display
        tvTaskDueDate.text = task.getFormattedDateTime()

        // Notes
        if (task.notes.isNotBlank()) {
            layoutTaskNotes.visibility = View.VISIBLE
            tvTaskNotes.text = task.notes
        } else {
            layoutTaskNotes.visibility = View.GONE
        }

        // Priority Badge & Logic
        configurePriorityBadge(task.priority)

        // Urgency Badge & Countdown Logic
        val dueMillis = task.getDueDateMillis()
        val now = System.currentTimeMillis()
        val diffMillis = dueMillis - now
        configureUrgencyBadge(diffMillis, dueMillis)

        // Mahiru Voice Guidance Speech Bubble
        configureMahiruVoice(task, diffMillis)

        // Configure Snooze Options based on Difficulty
        configureSnoozeOptions(task.priority)
    }

    private fun configurePriorityBadge(priority: Int) {
        when (priority) {
            1 -> {
                tvPriorityBadge.text = "⚡ P1 • MENDESAK"
                tvPriorityBadge.setBackgroundResource(R.drawable.bg_badge_p1)
                tvPriorityBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p1))
                tvTaskDifficultyDetail.text = "Tingkat 5/5 • P1 (Sangat Sulit & Mendesak) ★★★★★"
            }
            2 -> {
                tvPriorityBadge.text = "⚠️ P2 • PENTING"
                tvPriorityBadge.setBackgroundResource(R.drawable.bg_badge_p2)
                tvPriorityBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p2))
                tvTaskDifficultyDetail.text = "Tingkat 4/5 • P2 (Tingkat Tinggi & Penting) ★★★★☆"
            }
            3 -> {
                tvPriorityBadge.text = "📌 P3 • SEDANG"
                tvPriorityBadge.setBackgroundResource(R.drawable.bg_badge_p3)
                tvPriorityBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p3))
                tvTaskDifficultyDetail.text = "Tingkat 3/5 • P3 (Tingkat Sedang & Terencana) ★★★☆☆"
            }
            4 -> {
                tvPriorityBadge.text = "☕ P4 • SANTAI"
                tvPriorityBadge.setBackgroundResource(R.drawable.bg_badge_p4)
                tvPriorityBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p4))
                tvTaskDifficultyDetail.text = "Tingkat 1-2/5 • P4 (Tugas Santai & Fleksibel) ★★☆☆☆"
            }
            else -> {
                tvPriorityBadge.text = "⚠️ P2 • PENTING"
                tvPriorityBadge.setBackgroundResource(R.drawable.bg_badge_p2)
                tvPriorityBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p2))
                tvTaskDifficultyDetail.text = "Tingkat 4/5 • P2 (Tingkat Tinggi & Penting) ★★★★☆"
            }
        }
    }

    private fun configureUrgencyBadge(diffMillis: Long, dueMillis: Long) {
        val diffMinutes = ((diffMillis + 30000L) / 60000L).coerceAtLeast(1L)
        val diffHours = ((diffMillis + 1800000L) / 3600000L).coerceAtLeast(1L)

        when {
            diffMillis < 0 -> {
                val overdueMinutes = Math.abs(diffMillis) / 60000
                val overdueText = if (overdueMinutes < 60) {
                    "${overdueMinutes}m Lalu"
                } else {
                    "${overdueMinutes / 60}j Lalu"
                }
                tvUrgencyBadge.text = "🚨 LEWAT $overdueText"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_urgency_red)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.urgency_red))
                tvTaskTimeStatusDetail.text = "Terlewat $overdueMinutes menit lalu (Segera selesaikan!)"
            }
            diffMillis <= 15 * 60 * 1000L -> {
                tvUrgencyBadge.text = "⏰ DEADLINE!"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_urgency_red)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.urgency_red))
                tvTaskTimeStatusDetail.text = "Waktu habis! Tenggat sekarang juga."
            }
            diffMillis <= 60 * 60 * 1000L -> {
                tvUrgencyBadge.text = "⚠️ SISA ${diffMinutes}M"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_urgency_amber)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.urgency_amber))
                tvTaskTimeStatusDetail.text = "Tersisa $diffMinutes menit lagi (Fase Kritis)"
            }
            diffMillis <= 3 * 3600 * 1000L -> {
                tvUrgencyBadge.text = "⏳ SISA ${diffHours} JAM"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_urgency_amber)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.urgency_amber))
                tvTaskTimeStatusDetail.text = "Tersisa $diffHours jam lagi (Mulai kerjakan)"
            }
            diffMillis <= 24 * 3600 * 1000L -> {
                val timeStr = SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(dueMillis))
                tvUrgencyBadge.text = "📅 HARI INI $timeStr"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_p3)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p3))
                tvTaskTimeStatusDetail.text = "Jadwal tenggat hari ini pukul $timeStr WIB"
            }
            else -> {
                val dateStr = SimpleDateFormat("dd MMM • HH:mm", Locale.forLanguageTag("id-ID")).format(Date(dueMillis))
                tvUrgencyBadge.text = "🌸 $dateStr"
                tvUrgencyBadge.setBackgroundResource(R.drawable.bg_badge_p3)
                tvUrgencyBadge.setTextColor(ContextCompat.getColor(this, R.color.priority_p3))
                tvTaskTimeStatusDetail.text = "Jadwal tenggat pada $dateStr WIB"
            }
        }
    }

    private fun configureMahiruVoice(task: Task, diffMillis: Long) {
        val diffMinutes = ((diffMillis + 30000L) / 60000L).coerceAtLeast(1L)
        val diffHours = ((diffMillis + 1800000L) / 3600000L).coerceAtLeast(1L)

        val voice = when {
            diffMillis < 0 -> {
                when (task.priority) {
                    1 -> "Ferdinand-kun! Ini tugas penting tingkat sulit (P1) dan sudah terlewat! Segera bereskan sekarang ya sayang, Mahiru temani sampai tuntas! 🚨"
                    2 -> "Ferdinand-kun, tugas pentingmu sudah melewati tenggat. Jangan panik, yuk kita selesaikan sekarang bersama Mahiru ya~ 💕"
                    else -> "Tenggat tugas '${task.title}' sudah lewat nih sayang. Yuk selesaikan sekarang agar pikiranmu tenang~ 🌸"
                }
            }
            diffMillis <= 15 * 60 * 1000L -> {
                when (task.priority) {
                    1 -> "WAKTU KRITIS! Tinggal beberapa menit lagi untuk tugas P1 ini Ferdinand-kun! Fokus penuh dan tuntaskan sekarang ya sayang! ⚡"
                    2 -> "Tenggat waktu sudah tiba sayang! Segera finalisasi '${task.title}' dan kumpulkan ya~ Semangat Ferdinand-kun! 🌸"
                    else -> "Waktunya menyelesaikan tugas ini ya Ferdinand-kun~ Mahiru ada di sini mendampingimu ✨"
                }
            }
            diffMillis <= 60 * 60 * 1000L -> {
                when (task.priority) {
                    1 -> "Ferdinand-kun, sisa $diffMinutes menit lagi! Tugas ini sulit & krusial, tutup distraksi lain dan fokus sekarang ya sayang~ Mahiru percaya kamu bisa! 💕⚡"
                    2 -> "Tinggal 1 jam lagi nih sayang. Sedikit lagi selesai kok Ferdinand-kun, yuk push terakhir! 🌸"
                    else -> "Tinggal 1 jam lagi untuk '${task.title}'. Ayo diselesaikan santai selagi ada waktu ya sayang~ ✨"
                }
            }
            diffMillis <= 3 * 3600 * 1000L -> {
                when (task.priority) {
                    1 -> "Tinggal $diffHours jam lagi untuk tugas P1! Tugas tingkat ini butuh konsentrasi tinggi, yuk mulai dicicil sekarang sayang~ ⚡"
                    2 -> "Tinggal $diffHours jam lagi Ferdinand-kun. Yuk dicicil dari sekarang biar nanti tidak terburu-buru~ 🌸"
                    else -> "Ada tugas tingkat sedang yang menunggumu. Luangkan waktu luang untuk mengerjakannya ya~ ☕"
                }
            }
            task.isDueToday() -> {
                val timeStr = SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(task.getDueDateMillis()))
                when (task.priority) {
                    1 -> "Ferdinand-kun, tugas prioritas 1 '${task.title}' deadline hari ini jam $timeStr WIB! Luangkan fokus terbaikmu ya sayang, jangan ditunda lagi~ ⚡"
                    2 -> "Tugas penting '${task.title}' dijadwalkan hari ini jam $timeStr WIB. Yuk mulai dicicil dari sekarang ya sayang~ 🌸"
                    else -> "Tugas '${task.title}' ada tenggat hari ini jam $timeStr WIB. Selesaikan pelan-pelan selagi sempat ya sayang~ ☕"
                }
            }
            diffMillis <= 36 * 3600 * 1000L -> {
                when (task.priority) {
                    1 -> "Pengingat awal ya Ferdinand-kun: Besok ada tugas prioritas 1 (sulit & penting)! Jangan mepet belajarnya ya sayang~ 🌸"
                    2 -> "Besok ada deadline tugas penting nih sayang. Mahiru ingatkan agar Ferdinand-kun bisa atur jadwal hari ini~ 💕"
                    else -> "Ada tugas santai yang menantimu besok. Jangan lupa dicatat ya Ferdinand-kun~ ☕"
                }
            }
            else -> {
                "Ferdinand-kun, tugas '${task.title}' dijadwalkan dengan rapi. Semangat menjalani hari ya sayang~ 🌸"
            }
        }

        tvMahiruVoiceMessage.text = voice
    }

    private fun configureSnoozeOptions(priority: Int) {
        when (priority) {
            1 -> {
                tvSnoozeHeader.text = "Tunda Tugas Kritis P1 (Maksimal 15 Menit):"
                btnSnoozeOpt1.text = "5 Menit ⚡"
                btnSnoozeOpt1.setOnClickListener { executeSnooze(5) }

                btnSnoozeOpt2.text = "10 Menit ⏳"
                btnSnoozeOpt2.setOnClickListener { executeSnooze(10) }

                btnSnoozeOpt3.text = "15 Menit ⏰"
                btnSnoozeOpt3.setOnClickListener { executeSnooze(15) }
            }
            2 -> {
                tvSnoozeHeader.text = "Pilih Waktu Tunda Pengingat (P2):"
                btnSnoozeOpt1.text = "10 Menit ⏳"
                btnSnoozeOpt1.setOnClickListener { executeSnooze(10) }

                btnSnoozeOpt2.text = "30 Menit ⏰"
                btnSnoozeOpt2.setOnClickListener { executeSnooze(30) }

                btnSnoozeOpt3.text = "1 Jam 📅"
                btnSnoozeOpt3.setOnClickListener { executeSnooze(60) }
            }
            else -> {
                tvSnoozeHeader.text = "Pilih Waktu Tunda Pengingat:"
                btnSnoozeOpt1.text = "15 Menit ⏳"
                btnSnoozeOpt1.setOnClickListener { executeSnooze(15) }

                btnSnoozeOpt2.text = "1 Jam ⏰"
                btnSnoozeOpt2.setOnClickListener { executeSnooze(60) }

                btnSnoozeOpt3.text = "3 Jam 📅"
                btnSnoozeOpt3.setOnClickListener { executeSnooze(180) }
            }
        }
    }

    private fun setupListeners() {
        // Complete Task Action
        btnComplete.setOnClickListener {
            executeComplete()
        }

        // Snooze Button -> Show inline options
        btnSnooze.setOnClickListener {
            layoutMainActions.visibility = View.GONE
            layoutSnoozeOptions.visibility = View.VISIBLE
        }

        // Cancel Snooze Button -> Hide inline options
        btnCancelSnooze.setOnClickListener {
            layoutSnoozeOptions.visibility = View.GONE
            layoutMainActions.visibility = View.VISIBLE
        }

        // Close Button (Dismiss popup without canceling notification)
        btnClosePopup.setOnClickListener {
            finish()
        }

        // Open App Button
        tvOpenApp.setOnClickListener {
            dismissNotification()
            val mainIntent = Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                putExtra("highlight_task_id", taskId)
            }
            startActivity(mainIntent)
            finish()
        }
    }

    private fun executeComplete() {
        val task = currentTask ?: return
        dismissNotification()

        executor.execute {
            if (task.id > 0) {
                db.markTaskComplete(task.id, true)
                AlarmScheduler.cancelTaskAlarms(this, task.id)
                TaskSyncManager.syncQuick(this)
            }

            runOnUiThread {
                Toast.makeText(
                    this,
                    "Hebat Ferdinand-kun! Tugas diselesaikan dengan sempurna~ 🌸✨",
                    Toast.LENGTH_LONG
                ).show()
                finish()
            }
        }
    }

    private fun executeSnooze(minutes: Int) {
        val task = currentTask ?: return
        dismissNotification()

        AlarmScheduler.scheduleSnooze(
            context = this,
            taskId = task.id,
            taskTitle = task.title,
            keperluan = task.keperluan,
            snoozeMinutes = minutes
        )

        Toast.makeText(
            this,
            "Siap! Mahiru ingatkan lagi dalam $minutes menit ya sayang~ 💕",
            Toast.LENGTH_SHORT
        ).show()

        finish()
    }

    private fun dismissNotification() {
        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (notificationId != 0) {
            notificationManager.cancel(notificationId)
        }
    }

    private fun triggerHapticFeedback() {
        try {
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vibratorManager = getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager
                vibratorManager?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            }

            val pattern = if (currentTask?.priority == 1) {
                longArrayOf(0, 350, 150, 350)
            } else {
                longArrayOf(0, 250)
            }

            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vibrator?.vibrate(VibrationEffect.createWaveform(pattern, -1))
            } else {
                @Suppress("DEPRECATION")
                vibrator?.vibrate(pattern, -1)
            }
        } catch (e: Exception) {
            // Safe fallback if vibration permission or hardware fails
        }
    }
}
