package com.ferdinand.taskflow.ui

import android.graphics.Color
import android.graphics.Paint
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.ImageButton
import android.widget.TextView
import androidx.appcompat.widget.PopupMenu
import androidx.core.content.ContextCompat
import androidx.recyclerview.widget.RecyclerView
import com.ferdinand.taskflow.R
import com.ferdinand.taskflow.data.Task
import com.google.android.material.checkbox.MaterialCheckBox

class TaskAdapter(
    private var tasks: List<Task>,
    private val onTaskToggle: (Task, Boolean) -> Unit,
    private val onTaskDelete: (Task) -> Unit,
    private val onTaskSnooze: (Task, Int) -> Unit
) : RecyclerView.Adapter<TaskAdapter.TaskViewHolder>() {

    class TaskViewHolder(itemView: View) : RecyclerView.ViewHolder(itemView) {
        val tvPriorityBadge: TextView = itemView.findViewById(R.id.tvPriorityBadge)
        val tvUrgencyBadge: TextView = itemView.findViewById(R.id.tvUrgencyBadge)
        val tvSyncIcon: TextView = itemView.findViewById(R.id.tvSyncIcon)
        val btnTaskMenu: ImageButton = itemView.findViewById(R.id.btnTaskMenu)
        val cbComplete: MaterialCheckBox = itemView.findViewById(R.id.cbComplete)
        val tvTaskTitle: TextView = itemView.findViewById(R.id.tvTaskTitle)
        val tvTaskKeperluan: TextView = itemView.findViewById(R.id.tvTaskKeperluan)
        val tvTaskDueDate: TextView = itemView.findViewById(R.id.tvTaskDueDate)
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): TaskViewHolder {
        val view = LayoutInflater.from(parent.context).inflate(R.layout.item_task, parent, false)
        return TaskViewHolder(view)
    }

    override fun onBindViewHolder(holder: TaskViewHolder, position: Int) {
        val task = tasks[position]
        val context = holder.itemView.context

        // Title & Strikethrough
        holder.tvTaskTitle.text = task.title
        if (task.isCompleted()) {
            holder.tvTaskTitle.paintFlags = holder.tvTaskTitle.paintFlags or Paint.STRIKE_THRU_TEXT_FLAG
            holder.tvTaskTitle.setTextColor(ContextCompat.getColor(context, R.color.text_muted))
        } else {
            holder.tvTaskTitle.paintFlags = holder.tvTaskTitle.paintFlags and Paint.STRIKE_THRU_TEXT_FLAG.inv()
            holder.tvTaskTitle.setTextColor(ContextCompat.getColor(context, R.color.text_primary))
        }

        // Keperluan
        if (task.keperluan.isNotEmpty()) {
            holder.tvTaskKeperluan.visibility = View.VISIBLE
            holder.tvTaskKeperluan.text = task.keperluan
        } else {
            holder.tvTaskKeperluan.visibility = View.GONE
        }

        // Due Date
        holder.tvTaskDueDate.text = task.getFormattedDateTime()

        // Checkbox state (detaching listener before setting isChecked to avoid recursion)
        holder.cbComplete.setOnCheckedChangeListener(null)
        holder.cbComplete.isChecked = task.isCompleted()
        holder.cbComplete.setOnCheckedChangeListener { _, isChecked ->
            onTaskToggle(task, isChecked)
        }

        // Tap on card body to toggle task completion immediately
        holder.itemView.setOnClickListener {
            onTaskToggle(task, !task.isCompleted())
        }

        // Priority Badge
        holder.tvPriorityBadge.text = when (task.priority) {
            1 -> "P1 ⚡"
            2 -> "P2 ⚠️"
            3 -> "P3 📌"
            4 -> "P4 ☕"
            else -> "P2"
        }
        val (pColor, pBg) = when (task.priority) {
            1 -> Pair(R.color.priority_p1, R.color.priority_p1_bg)
            2 -> Pair(R.color.priority_p2, R.color.priority_p2_bg)
            3 -> Pair(R.color.priority_p3, R.color.priority_p3_bg)
            4 -> Pair(R.color.priority_p4, R.color.priority_p4_bg)
            else -> Pair(R.color.priority_p2, R.color.priority_p2_bg)
        }
        holder.tvPriorityBadge.setTextColor(ContextCompat.getColor(context, pColor))

        // Urgency Badge
        val (stage, urgencyText) = task.getUrgencyPill()
        holder.tvUrgencyBadge.text = urgencyText
        when (stage) {
            "OVERDUE" -> {
                holder.tvUrgencyBadge.setTextColor(Color.parseColor("#E11D48"))
            }
            "CRITICAL" -> {
                holder.tvUrgencyBadge.setTextColor(Color.parseColor("#DC2626"))
            }
            "URGENT" -> {
                holder.tvUrgencyBadge.setTextColor(Color.parseColor("#EA580C"))
            }
            "TODAY" -> {
                holder.tvUrgencyBadge.setTextColor(Color.parseColor("#D97706"))
            }
            "SELESAI" -> {
                holder.tvUrgencyBadge.setTextColor(Color.parseColor("#059669"))
            }
            else -> {
                holder.tvUrgencyBadge.setTextColor(ContextCompat.getColor(context, R.color.text_muted))
            }
        }

        // Sync Icon
        if (task.syncStatus == Task.SYNC_STATUS_SYNCED && task.serverId != null) {
            holder.tvSyncIcon.text = "☁️"
            holder.tvSyncIcon.contentDescription = "Tersinkronisasi dengan Laptop"
        } else {
            holder.tvSyncIcon.text = "📱"
            holder.tvSyncIcon.contentDescription = "Tersimpan di HP (Menunggu Laptop)"
        }

        // Popup Menu (Selesaikan, Tunda, Hapus)
        holder.btnTaskMenu.setOnClickListener { v ->
            val popup = PopupMenu(context, v)
            popup.menu.add(0, 0, 0, if (task.isCompleted()) "↩️ Buka Kembali Tugas" else "✅ Selesaikan Sekarang")
            popup.menu.add(0, 1, 1, "⏳ Tunda 10 Menit")
            popup.menu.add(0, 2, 2, "⏳ Tunda 1 Jam")
            popup.menu.add(0, 3, 3, "🗑️ Hapus Tugas")

            popup.setOnMenuItemClickListener { item ->
                when (item.itemId) {
                    0 -> {
                        onTaskToggle(task, !task.isCompleted())
                        true
                    }
                    1 -> {
                        onTaskSnooze(task, 10)
                        true
                    }
                    2 -> {
                        onTaskSnooze(task, 60)
                        true
                    }
                    3 -> {
                        onTaskDelete(task)
                        true
                    }
                    else -> false
                }
            }
            popup.show()
        }
    }

    override fun getItemCount(): Int = tasks.size

    fun updateData(newTasks: List<Task>) {
        this.tasks = newTasks
        notifyDataSetChanged()
    }
}
