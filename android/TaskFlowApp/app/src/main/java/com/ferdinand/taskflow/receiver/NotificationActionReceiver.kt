package com.ferdinand.taskflow.receiver

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.widget.Toast
import com.ferdinand.taskflow.data.TaskDatabaseHelper
import com.ferdinand.taskflow.sync.TaskSyncManager
import java.util.concurrent.Executors

class NotificationActionReceiver : BroadcastReceiver() {

    companion object {
        const val ACTION_COMPLETE = "com.ferdinand.taskflow.ACTION_COMPLETE"
        const val ACTION_SNOOZE = "com.ferdinand.taskflow.ACTION_SNOOZE"
    }

    private val executor = Executors.newSingleThreadExecutor()

    override fun onReceive(context: Context, intent: Intent) {
        val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val notificationId = intent.getIntExtra("notification_id", 0)
        val taskId = intent.getIntExtra("task_id", 0)

        if (notificationId != 0) {
            notificationManager.cancel(notificationId)
        }

        when (intent.action) {
            ACTION_COMPLETE -> {
                if (taskId != 0) {
                    executor.execute {
                        val db = TaskDatabaseHelper(context)
                        db.markTaskComplete(taskId, true)
                        AlarmScheduler.cancelTaskAlarms(context, taskId)

                        // Trigger sync cepat jika laptop menyala
                        TaskSyncManager.syncQuick(context)

                        Handler(Looper.getMainLooper()).post {
                            Toast.makeText(
                                context,
                                "Hebat Ferdinand-kun! Tugas diselesaikan~ 🌸✨",
                                Toast.LENGTH_LONG
                            ).show()
                        }
                    }
                }
            }

            ACTION_SNOOZE -> {
                val taskTitle = intent.getStringExtra("task_title") ?: "Tugas"
                val taskKeperluan = intent.getStringExtra("task_keperluan") ?: ""
                val snoozeMinutes = intent.getIntExtra("snooze_minutes", 10)

                AlarmScheduler.scheduleSnooze(context, taskId, taskTitle, taskKeperluan, snoozeMinutes)

                Toast.makeText(
                    context,
                    "Siap! Mahiru ingatkan lagi dalam $snoozeMinutes menit ya sayang~ 💕",
                    Toast.LENGTH_SHORT
                ).show()
            }
        }
    }
}
