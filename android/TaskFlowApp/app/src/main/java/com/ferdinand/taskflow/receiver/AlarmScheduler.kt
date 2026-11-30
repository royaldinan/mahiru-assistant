package com.ferdinand.taskflow.receiver

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import com.ferdinand.taskflow.MainActivity
import com.ferdinand.taskflow.data.Task
import com.ferdinand.taskflow.data.TaskDatabaseHelper

object AlarmScheduler {

    private const val TAG = "AlarmScheduler"

    const val STAGE_H24 = 0
    const val STAGE_H3 = 1
    const val STAGE_H1 = 2
    const val STAGE_DUE = 3
    const val STAGE_H6 = 4
    const val STAGE_H2 = 5
    const val STAGE_M30 = 6
    const val STAGE_SNOOZE = 9

    fun scheduleTaskAlarms(context: Context, task: Task) {
        if (task.isCompleted()) {
            cancelTaskAlarms(context, task.id)
            return
        }

        val dueMillis = task.getDueDateMillis()
        val now = System.currentTimeMillis()
        if (dueMillis <= now) {
            return
        }

        val alarmManager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return

        // Tahap Pengingat Mahiru Berdasarkan Tingkat Kesulitan & Urgensi
        val stages = when (task.priority) {
            1 -> listOf(
                Triple(STAGE_H24, 24 * 3600 * 1000L, "Besok ada tugas kritis P1! 📅"),
                Triple(STAGE_H6, 6 * 3600 * 1000L, "Tinggal 6 jam untuk tugas sulit P1! ⚡"),
                Triple(STAGE_H3, 3 * 3600 * 1000L, "Tinggal 3 jam lagi! Fokus penuh P1 🌸"),
                Triple(STAGE_H1, 1 * 3600 * 1000L, "PERHATIAN! 1 jam lagi deadline P1! ⚠️"),
                Triple(STAGE_M30, 30 * 60 * 1000L, "KRITIS! 30 menit lagi deadline P1! 🚨"),
                Triple(STAGE_DUE, 0L, "WAKTU HABIS! Deadline P1 sekarang, segera kumpulkan sayang! 🚨")
            )
            2 -> listOf(
                Triple(STAGE_H24, 24 * 3600 * 1000L, "Besok ada deadline penting! 📅"),
                Triple(STAGE_H3, 3 * 3600 * 1000L, "Tinggal 3 jam lagi! Yuk mulai dicicil 🌸"),
                Triple(STAGE_H1, 1 * 3600 * 1000L, "PERHATIAN! 1 jam lagi deadline! ⚠️"),
                Triple(STAGE_DUE, 0L, "WAKTU HABIS! Deadline sekarang, segera kumpulkan ya sayang! 🚨")
            )
            3 -> listOf(
                Triple(STAGE_H24, 24 * 3600 * 1000L, "Besok ada tugas tingkat sedang 📅"),
                Triple(STAGE_H2, 2 * 3600 * 1000L, "Tinggal 2 jam lagi, yuk diselesaikan 📌"),
                Triple(STAGE_DUE, 0L, "WAKTU HABIS! Waktunya menyelesaikan tugas ya sayang~ 🌸")
            )
            else -> listOf(
                Triple(STAGE_H3, 3 * 3600 * 1000L, "Tugas santai bisa mulai diselesaikan ☕"),
                Triple(STAGE_DUE, 0L, "Tenggat tugas santai telah tiba ya sayang~ ☕")
            )
        }

        for ((stageCode, offsetMillis, alertPrefix) in stages) {
            val triggerTime = dueMillis - offsetMillis
            if (triggerTime > now) {
                val reqCode = (task.id * 10) + stageCode
                val intent = Intent(context, ReminderReceiver::class.java).apply {
                    action = ReminderReceiver.ACTION_REMINDER_ALARM
                    putExtra("task_id", task.id)
                    putExtra("task_title", task.title)
                    putExtra("task_keperluan", task.keperluan)
                    putExtra("task_theme", task.theme)
                    putExtra("task_priority", task.priority)
                    putExtra("task_due_date", task.dueDate)
                    putExtra("task_notes", task.notes)
                    putExtra("alert_prefix", alertPrefix)
                    putExtra("stage_code", stageCode)
                }

                val pendingIntent = PendingIntent.getBroadcast(
                    context,
                    reqCode,
                    intent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )

                try {
                    // Gunakan setAlarmClock untuk menembus Doze mode / proteksi baterai Infinix XOS
                    val showIntent = Intent(context, MainActivity::class.java)
                    val showPending = PendingIntent.getActivity(
                        context,
                        reqCode,
                        showIntent,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                    )

                    val clockInfo = AlarmManager.AlarmClockInfo(triggerTime, showPending)
                    alarmManager.setAlarmClock(clockInfo, pendingIntent)
                    Log.d(TAG, "Alarm registered for task ${task.id} stage $stageCode at $triggerTime")
                } catch (e: SecurityException) {
                    // Fallback jika permission exact alarm belum diizinkan user
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                        alarmManager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerTime, pendingIntent)
                    } else {
                        alarmManager.setExact(AlarmManager.RTC_WAKEUP, triggerTime, pendingIntent)
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Failed scheduling alarm for task ${task.id}: ${e.message}")
                }
            }
        }
    }

    fun scheduleSnooze(context: Context, taskId: Int, taskTitle: String, keperluan: String, snoozeMinutes: Int) {
        val alarmManager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        val triggerTime = System.currentTimeMillis() + (snoozeMinutes * 60 * 1000L)
        val reqCode = (taskId * 10) + STAGE_SNOOZE

        val intent = Intent(context, ReminderReceiver::class.java).apply {
            action = ReminderReceiver.ACTION_REMINDER_ALARM
            putExtra("task_id", taskId)
            putExtra("task_title", taskTitle)
            putExtra("task_keperluan", keperluan)
            putExtra("alert_prefix", "Pengingat tunda ($snoozeMinutes menit) ⏳")
            putExtra("stage_code", STAGE_SNOOZE)
        }

        val pendingIntent = PendingIntent.getBroadcast(
            context,
            reqCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        try {
            val showIntent = Intent(context, MainActivity::class.java)
            val showPending = PendingIntent.getActivity(
                context,
                reqCode,
                showIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            val clockInfo = AlarmManager.AlarmClockInfo(triggerTime, showPending)
            alarmManager.setAlarmClock(clockInfo, pendingIntent)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                alarmManager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerTime, pendingIntent)
            } else {
                alarmManager.setExact(AlarmManager.RTC_WAKEUP, triggerTime, pendingIntent)
            }
        }
    }

    fun cancelTaskAlarms(context: Context, taskId: Int) {
        val alarmManager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        val stages = listOf(STAGE_H24, STAGE_H6, STAGE_H3, STAGE_H2, STAGE_H1, STAGE_M30, STAGE_DUE, STAGE_SNOOZE)

        for (stage in stages) {
            val reqCode = (taskId * 10) + stage
            val intent = Intent(context, ReminderReceiver::class.java).apply {
                action = ReminderReceiver.ACTION_REMINDER_ALARM
            }
            val pendingIntent = PendingIntent.getBroadcast(
                context,
                reqCode,
                intent,
                PendingIntent.FLAG_NO_CREATE or PendingIntent.FLAG_IMMUTABLE
            )
            if (pendingIntent != null) {
                alarmManager.cancel(pendingIntent)
                pendingIntent.cancel()
            }
        }
    }

    fun rescheduleAllAlarms(context: Context) {
        val db = TaskDatabaseHelper(context)
        val activeTasks = db.getActiveReminders()
        Log.d(TAG, "Rescheduling ${activeTasks.size} active tasks from local database")
        for (task in activeTasks) {
            scheduleTaskAlarms(context, task)
        }
    }
}
