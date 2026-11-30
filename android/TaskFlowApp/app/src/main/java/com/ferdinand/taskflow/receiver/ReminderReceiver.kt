package com.ferdinand.taskflow.receiver

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import androidx.core.app.NotificationCompat
import com.ferdinand.taskflow.MainActivity
import com.ferdinand.taskflow.R
import com.ferdinand.taskflow.ui.TaskReminderPopupActivity
import android.util.Log

class ReminderReceiver : BroadcastReceiver() {

    companion object {
        private const val TAG = "ReminderReceiver"
        const val ACTION_REMINDER_ALARM = "com.ferdinand.taskflow.REMINDER_ALARM"
        const val CHANNEL_ID = "mahiru_reminder_channel_v3"
    }

    override fun onReceive(context: Context, intent: Intent) {
        val taskId = intent.getIntExtra("task_id", 0)
        val taskTitle = intent.getStringExtra("task_title") ?: "Tugas Penting"
        val taskKeperluan = intent.getStringExtra("task_keperluan") ?: ""
        val taskTheme = intent.getStringExtra("task_theme") ?: "Kuliah"
        val taskPriority = intent.getIntExtra("task_priority", 2)
        val taskDueDate = intent.getStringExtra("task_due_date") ?: ""
        val taskNotes = intent.getStringExtra("task_notes") ?: ""
        val alertPrefix = intent.getStringExtra("alert_prefix") ?: "Pengingat Deadline!"
        val stageCode = intent.getIntExtra("stage_code", 0)

        val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        // Custom vibration pattern based on task difficulty
        val vibrationPattern = when (taskPriority) {
            1 -> longArrayOf(0, 600, 200, 600, 200, 800)
            2 -> longArrayOf(0, 500, 200, 500, 200, 500)
            else -> longArrayOf(0, 400, 200, 400)
        }

        // Setup Notification Channel with Standard Importance so it stays in drawer/status bar without dropping heads-up banner over popup
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val audioAttributes = AudioAttributes.Builder()
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .setUsage(AudioAttributes.USAGE_ALARM)
                .build()

            val soundUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
                ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)

            val channel = NotificationChannel(
                CHANNEL_ID,
                "Pengingat Mahiru Shiina 🌸",
                NotificationManager.IMPORTANCE_DEFAULT
            ).apply {
                description = "Notifikasi pengingat tenggat tugas Mahiru Shiina (Prioritas Tinggi)"
                enableVibration(true)
                this.vibrationPattern = vibrationPattern
                setSound(soundUri, audioAttributes)
                lockscreenVisibility = NotificationCompat.VISIBILITY_PUBLIC
                setShowBadge(true)
            }
            notificationManager.createNotificationChannel(channel)
        }

        // 1. Popup Activity Intent (Floating Dialog Window / Termux Flow)
        val popupIntent = Intent(context, TaskReminderPopupActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("task_id", taskId)
            putExtra("stage_code", stageCode)
            putExtra("alert_prefix", alertPrefix)
            putExtra("task_title", taskTitle)
            putExtra("task_keperluan", taskKeperluan)
            putExtra("task_theme", taskTheme)
            putExtra("task_priority", taskPriority)
            putExtra("task_due_date", taskDueDate)
            putExtra("task_notes", taskNotes)
        }

        val pendingPopup = PendingIntent.getActivity(
            context,
            (taskId * 100) + 99,
            popupIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        // 2. Action Button: Selesai ✅
        val completeIntent = Intent(context, NotificationActionReceiver::class.java).apply {
            action = NotificationActionReceiver.ACTION_COMPLETE
            putExtra("task_id", taskId)
            putExtra("notification_id", (taskId * 10) + stageCode)
        }
        val pendingComplete = PendingIntent.getBroadcast(
            context,
            (taskId * 100) + 1,
            completeIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        // 3. Action Buttons for Snooze (Adjusted by Priority)
        val snoozeMin1 = if (taskPriority == 1) 5 else 10
        val snooze1Intent = Intent(context, NotificationActionReceiver::class.java).apply {
            action = NotificationActionReceiver.ACTION_SNOOZE
            putExtra("task_id", taskId)
            putExtra("task_title", taskTitle)
            putExtra("task_keperluan", taskKeperluan)
            putExtra("snooze_minutes", snoozeMin1)
            putExtra("notification_id", (taskId * 10) + stageCode)
        }
        val pendingSnooze1 = PendingIntent.getBroadcast(
            context,
            (taskId * 100) + 2,
            snooze1Intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val snoozeMin2 = if (taskPriority == 1) 15 else 60
        val snooze2Intent = Intent(context, NotificationActionReceiver::class.java).apply {
            action = NotificationActionReceiver.ACTION_SNOOZE
            putExtra("task_id", taskId)
            putExtra("task_title", taskTitle)
            putExtra("task_keperluan", taskKeperluan)
            putExtra("snooze_minutes", snoozeMin2)
            putExtra("notification_id", (taskId * 10) + stageCode)
        }
        val pendingSnooze2 = PendingIntent.getBroadcast(
            context,
            (taskId * 100) + 3,
            snooze2Intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val soundUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
        val bodyText = if (taskKeperluan.isNotEmpty()) {
            "Ferdinand-kun, waktunya: $taskTitle ($taskKeperluan)! Mahiru ingatkan agar tidak terlewat ya sayang~ 💕"
        } else {
            "Ferdinand-kun, waktunya menyelesaikan: $taskTitle! Semangat ya sayang~ 💕"
        }

        val notificationId = if (taskId > 0) (taskId * 10) + stageCode else 99999

        val powerManager = context.getSystemService(Context.POWER_SERVICE) as? android.os.PowerManager
        val isScreenInteractive = powerManager?.isInteractive ?: true

        val notificationBuilder = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("🌸 Mahiru Shiina • $alertPrefix")
            .setContentText(bodyText)
            .setStyle(NotificationCompat.BigTextStyle().bigText(bodyText))
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setAutoCancel(true)
            .setSound(soundUri)
            .setVibrate(vibrationPattern)
            .setContentIntent(pendingPopup)
            .addAction(android.R.drawable.checkbox_on_background, "✅ Selesai", pendingComplete)
            .addAction(android.R.drawable.ic_lock_idle_alarm, "+${snoozeMin1}m", pendingSnooze1)
            .addAction(android.R.drawable.ic_lock_idle_alarm, "+${if (snoozeMin2 >= 60) "${snoozeMin2 / 60}j" else "${snoozeMin2}m"}", pendingSnooze2)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)

        // Hanya gunakan fullScreenIntent jika layar mati/terkunci agar tidak menimpa pop-up saat layar menyala
        if (!isScreenInteractive) {
            notificationBuilder.setFullScreenIntent(pendingPopup, true)
        }

        notificationManager.notify(notificationId, notificationBuilder.build())

        // Direct floating popup launch (Termux flow)
        try {
            context.startActivity(popupIntent)
            Log.d("ReminderReceiver", "Launched floating popup TaskReminderPopupActivity directly")
        } catch (e: Exception) {
            Log.e("ReminderReceiver", "Failed launching floating popup directly: ${e.message}")
        }
    }
}
