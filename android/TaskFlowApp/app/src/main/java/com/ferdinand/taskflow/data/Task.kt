package com.ferdinand.taskflow.data

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class Task(
    val id: Int = 0,
    val serverId: Int? = null,
    val title: String,
    val keperluan: String = "",
    val theme: String = "Kuliah",
    val priority: Int = 2,
    val dueDate: String,
    val notes: String = "",
    val status: String = "pending",
    val createdAt: String = "",
    val completedAt: String? = null,
    val syncStatus: String = SYNC_STATUS_SYNCED,
    val lastSyncedAt: Long = 0L
) {
    companion object {
        const val STATUS_PENDING = "pending"
        const val STATUS_COMPLETED = "completed"

        const val SYNC_STATUS_SYNCED = "SYNCED"
        const val SYNC_STATUS_PENDING_INSERT = "PENDING_INSERT"
        const val SYNC_STATUS_PENDING_UPDATE = "PENDING_UPDATE"
        const val SYNC_STATUS_PENDING_DELETE = "PENDING_DELETE"

        private val isoFormat = SimpleDateFormat("yyyy-MM-dd'T'HH:mm", Locale.getDefault())
        private val displayFormat = SimpleDateFormat("EEE, dd MMM yyyy • HH:mm", Locale.forLanguageTag("id-ID"))
        private val timeOnlyFormat = SimpleDateFormat("HH:mm", Locale.forLanguageTag("id-ID"))
    }

    fun isCompleted(): Boolean = status.equals(STATUS_COMPLETED, ignoreCase = true)

    fun getDueDateMillis(): Long {
        return try {
            val clean = if (dueDate.length >= 16) dueDate.substring(0, 16) else dueDate
            val date = isoFormat.parse(clean)
            date?.time ?: 0L
        } catch (e: Exception) {
            0L
        }
    }

    fun isOverdue(): Boolean {
        if (isCompleted()) return false
        val due = getDueDateMillis()
        return due in 1 until System.currentTimeMillis()
    }

    fun isDueToday(): Boolean {
        val due = getDueDateMillis()
        if (due <= 0) return false
        val today = SimpleDateFormat("yyyy-MM-dd", Locale.getDefault()).format(Date())
        val dueDay = SimpleDateFormat("yyyy-MM-dd", Locale.getDefault()).format(Date(due))
        return today == dueDay
    }

    fun getFormattedDateTime(): String {
        val due = getDueDateMillis()
        return if (due > 0) {
            displayFormat.format(Date(due))
        } else {
            dueDate
        }
    }

    fun getPriorityLabel(): String {
        return when (priority) {
            1 -> "P1 • Mendesak & Penting ⚡"
            2 -> "P2 • Penting ⚠️"
            3 -> "P3 • Sedang 📌"
            4 -> "P4 • Santai ☕"
            else -> "P2 • Normal"
        }
    }

    fun getUrgencyPill(): Pair<String, String> {
        if (isCompleted()) {
            return Pair("SELESAI", "Tugas selesai ✨")
        }
        val due = getDueDateMillis()
        val now = System.currentTimeMillis()
        if (due <= 0) return Pair("NORMAL", "Tanpa deadline")

        val diffMillis = due - now
        val diffHours = diffMillis / (3600.0 * 1000.0)

        return when {
            diffMillis < 0 -> Pair("OVERDUE", "Terlewat! 🚨")
            diffHours <= 1.0 -> Pair("CRITICAL", "Tinggal ${(diffMillis / 60000)} menit lagi! ⚠️")
            diffHours <= 3.0 -> Pair("URGENT", "Tinggal ${diffHours.toInt()} jam lagi! ⏰")
            isDueToday() -> Pair("TODAY", "Hari ini jam ${timeOnlyFormat.format(Date(due))} 📅")
            diffHours <= 24.0 -> Pair("APPROACHING", "Besok jam ${timeOnlyFormat.format(Date(due))} 🌸")
            else -> Pair("NORMAL", displayFormat.format(Date(due)))
        }
    }
}
