package com.ferdinand.taskflow.data

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class TaskDatabaseHelper(context: Context) : SQLiteOpenHelper(context, DATABASE_NAME, null, DATABASE_VERSION) {

    companion object {
        private const val DATABASE_NAME = "mahiru_offline_tasks.db"
        private const val DATABASE_VERSION = 1

        const val TABLE_TASKS = "tasks"
        const val COL_ID = "id"
        const val COL_SERVER_ID = "server_id"
        const val COL_TITLE = "title"
        const val COL_KEPERLUAN = "keperluan"
        const val COL_THEME = "theme"
        const val COL_PRIORITY = "priority"
        const val COL_DUE_DATE = "due_date"
        const val COL_NOTES = "notes"
        const val COL_STATUS = "status"
        const val COL_CREATED_AT = "created_at"
        const val COL_COMPLETED_AT = "completed_at"
        const val COL_SYNC_STATUS = "sync_status"
        const val COL_LAST_SYNCED_AT = "last_synced_at"

        const val TABLE_SETTINGS = "settings"
        const val COL_KEY = "key"
        const val COL_VALUE = "value"
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""
            CREATE TABLE $TABLE_TASKS (
                $COL_ID INTEGER PRIMARY KEY AUTOINCREMENT,
                $COL_SERVER_ID INTEGER UNIQUE,
                $COL_TITLE TEXT NOT NULL,
                $COL_KEPERLUAN TEXT,
                $COL_THEME TEXT,
                $COL_PRIORITY INTEGER DEFAULT 2,
                $COL_DUE_DATE TEXT NOT NULL,
                $COL_NOTES TEXT,
                $COL_STATUS TEXT DEFAULT 'pending',
                $COL_CREATED_AT TEXT,
                $COL_COMPLETED_AT TEXT,
                $COL_SYNC_STATUS TEXT DEFAULT '${Task.SYNC_STATUS_SYNCED}',
                $COL_LAST_SYNCED_AT INTEGER DEFAULT 0
            )
        """.trimIndent())

        db.execSQL("""
            CREATE TABLE $TABLE_SETTINGS (
                $COL_KEY TEXT PRIMARY KEY,
                $COL_VALUE TEXT
            )
        """.trimIndent())
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        db.execSQL("DROP TABLE IF EXISTS $TABLE_TASKS")
        db.execSQL("DROP TABLE IF EXISTS $TABLE_SETTINGS")
        onCreate(db)
    }

    fun getAllTasks(filter: String = "ALL", searchQuery: String = ""): List<Task> {
        val tasks = mutableListOf<Task>()
        val db = readableDatabase

        var selection = "($COL_SYNC_STATUS != '${Task.SYNC_STATUS_PENDING_DELETE}')"
        val selectionArgs = mutableListOf<String>()

        when (filter.uppercase(Locale.getDefault())) {
            "PENDING" -> {
                selection += " AND $COL_STATUS = 'pending'"
            }
            "COMPLETED" -> {
                selection += " AND $COL_STATUS = 'completed'"
            }
            "TODAY" -> {
                selection += " AND $COL_STATUS = 'pending'"
            }
        }

        if (searchQuery.isNotEmpty()) {
            selection += " AND ($COL_TITLE LIKE ? OR $COL_KEPERLUAN LIKE ? OR $COL_NOTES LIKE ?)"
            val q = "%$searchQuery%"
            selectionArgs.add(q)
            selectionArgs.add(q)
            selectionArgs.add(q)
        }

        val cursor = db.query(
            TABLE_TASKS,
            null,
            selection,
            if (selectionArgs.isNotEmpty()) selectionArgs.toTypedArray() else null,
            null,
            null,
            "CASE WHEN $COL_STATUS = 'pending' THEN 0 ELSE 1 END, $COL_DUE_DATE ASC, $COL_PRIORITY ASC"
        )

        cursor.use {
            while (it.moveToNext()) {
                val task = parseTask(it)
                if (filter.equals("TODAY", ignoreCase = true)) {
                    // Tugas hari ini DAN tugas yang terlewat kemarin tetap tampil agar bisa diselesaikan!
                    if (task.isDueToday() || task.isOverdue()) {
                        tasks.add(task)
                    }
                } else {
                    tasks.add(task)
                }
            }
        }

        return tasks
    }

    fun getTaskById(id: Int): Task? {
        val db = readableDatabase
        val cursor = db.query(
            TABLE_TASKS,
            null,
            "$COL_ID = ?",
            arrayOf(id.toString()),
            null,
            null,
            null
        )
        return cursor.use {
            if (it.moveToFirst()) parseTask(it) else null
        }
    }

    fun getTaskByServerId(serverId: Int): Task? {
        val db = readableDatabase
        val cursor = db.query(
            TABLE_TASKS,
            null,
            "$COL_SERVER_ID = ?",
            arrayOf(serverId.toString()),
            null,
            null,
            null
        )
        return cursor.use {
            if (it.moveToFirst()) parseTask(it) else null
        }
    }

    fun insertLocalTask(task: Task): Long {
        val db = writableDatabase
        val nowIso = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.getDefault()).format(Date())
        val values = ContentValues().apply {
            put(COL_SERVER_ID, task.serverId)
            put(COL_TITLE, task.title)
            put(COL_KEPERLUAN, task.keperluan)
            put(COL_THEME, task.theme)
            put(COL_PRIORITY, task.priority)
            put(COL_DUE_DATE, task.dueDate)
            put(COL_NOTES, task.notes)
            put(COL_STATUS, task.status)
            put(COL_CREATED_AT, if (task.createdAt.isNotEmpty()) task.createdAt else nowIso)
            put(COL_COMPLETED_AT, task.completedAt)
            put(COL_SYNC_STATUS, Task.SYNC_STATUS_PENDING_INSERT)
            put(COL_LAST_SYNCED_AT, System.currentTimeMillis())
        }
        return db.insert(TABLE_TASKS, null, values)
    }

    fun markTaskComplete(id: Int, isCompleted: Boolean): Boolean {
        val db = writableDatabase
        val nowIso = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.getDefault()).format(Date())
        val values = ContentValues().apply {
            put(COL_STATUS, if (isCompleted) Task.STATUS_COMPLETED else Task.STATUS_PENDING)
            put(COL_COMPLETED_AT, if (isCompleted) nowIso else null)
            put(COL_SYNC_STATUS, Task.SYNC_STATUS_PENDING_UPDATE)
        }
        val rows = db.update(TABLE_TASKS, values, "$COL_ID = ?", arrayOf(id.toString()))
        return rows > 0
    }

    fun deleteTask(id: Int): Boolean {
        val db = writableDatabase
        val task = getTaskById(id) ?: return false
        return if (task.serverId != null) {
            // Tandai untuk sinkronisasi delete ke server
            val values = ContentValues().apply {
                put(COL_SYNC_STATUS, Task.SYNC_STATUS_PENDING_DELETE)
            }
            db.update(TABLE_TASKS, values, "$COL_ID = ?", arrayOf(id.toString())) > 0
        } else {
            // Belum pernah ke server, langsung hapus lokal
            db.delete(TABLE_TASKS, "$COL_ID = ?", arrayOf(id.toString())) > 0
        }
    }

    fun getPendingSyncTasks(): List<Task> {
        val list = mutableListOf<Task>()
        val db = readableDatabase
        val cursor = db.query(
            TABLE_TASKS,
            null,
            "$COL_SYNC_STATUS != '${Task.SYNC_STATUS_SYNCED}'",
            null,
            null,
            null,
            null
        )
        cursor.use {
            while (it.moveToNext()) {
                list.add(parseTask(it))
            }
        }
        return list
    }

    fun upsertFromServer(serverTasks: List<Task>) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            val now = System.currentTimeMillis()
            for (st in serverTasks) {
                if (st.serverId == null) continue

                // Cek apakah tugas lokal ini sedang PENDING_UPDATE/PENDING_INSERT/PENDING_DELETE
                val existing = getTaskByServerId(st.serverId)
                if (existing != null) {
                    if (existing.syncStatus != Task.SYNC_STATUS_SYNCED) {
                        // Jangan overwrite perubahan lokal yang belum terkirim
                        continue
                    }
                    // Update data dari server
                    val values = ContentValues().apply {
                        put(COL_TITLE, st.title)
                        put(COL_KEPERLUAN, st.keperluan)
                        put(COL_THEME, st.theme)
                        put(COL_PRIORITY, st.priority)
                        put(COL_DUE_DATE, st.dueDate)
                        put(COL_NOTES, st.notes)
                        put(COL_STATUS, st.status)
                        put(COL_COMPLETED_AT, st.completedAt)
                        put(COL_SYNC_STATUS, Task.SYNC_STATUS_SYNCED)
                        put(COL_LAST_SYNCED_AT, now)
                    }
                    db.update(TABLE_TASKS, values, "$COL_SERVER_ID = ?", arrayOf(st.serverId.toString()))
                } else {
                    // Insert baru dari server
                    val values = ContentValues().apply {
                        put(COL_SERVER_ID, st.serverId)
                        put(COL_TITLE, st.title)
                        put(COL_KEPERLUAN, st.keperluan)
                        put(COL_THEME, st.theme)
                        put(COL_PRIORITY, st.priority)
                        put(COL_DUE_DATE, st.dueDate)
                        put(COL_NOTES, st.notes)
                        put(COL_STATUS, st.status)
                        put(COL_CREATED_AT, st.createdAt)
                        put(COL_COMPLETED_AT, st.completedAt)
                        put(COL_SYNC_STATUS, Task.SYNC_STATUS_SYNCED)
                        put(COL_LAST_SYNCED_AT, now)
                    }
                    db.insert(TABLE_TASKS, null, values)
                }
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun markSynced(localId: Int, serverId: Int) {
        val db = writableDatabase
        val values = ContentValues().apply {
            put(COL_SERVER_ID, serverId)
            put(COL_SYNC_STATUS, Task.SYNC_STATUS_SYNCED)
            put(COL_LAST_SYNCED_AT, System.currentTimeMillis())
        }
        db.update(TABLE_TASKS, values, "$COL_ID = ?", arrayOf(localId.toString()))
    }

    fun purgeDeleted(localId: Int) {
        val db = writableDatabase
        db.delete(TABLE_TASKS, "$COL_ID = ?", arrayOf(localId.toString()))
    }

    fun getActiveReminders(): List<Task> {
        val list = mutableListOf<Task>()
        val db = readableDatabase
        val cursor = db.query(
            TABLE_TASKS,
            null,
            "$COL_STATUS = 'pending' AND $COL_SYNC_STATUS != '${Task.SYNC_STATUS_PENDING_DELETE}'",
            null,
            null,
            null,
            "$COL_DUE_DATE ASC"
        )
        cursor.use {
            while (it.moveToNext()) {
                val t = parseTask(it)
                if (t.getDueDateMillis() > System.currentTimeMillis()) {
                    list.add(t)
                }
            }
        }
        return list
    }

    private fun parseTask(c: Cursor): Task {
        val serverIdCol = c.getColumnIndex(COL_SERVER_ID)
        val sId = if (!c.isNull(serverIdCol)) c.getInt(serverIdCol) else null

        val compAtCol = c.getColumnIndex(COL_COMPLETED_AT)
        val cAt = if (!c.isNull(compAtCol)) c.getString(compAtCol) else null

        return Task(
            id = c.getInt(c.getColumnIndexOrThrow(COL_ID)),
            serverId = sId,
            title = c.getString(c.getColumnIndexOrThrow(COL_TITLE)),
            keperluan = c.getString(c.getColumnIndexOrThrow(COL_KEPERLUAN)) ?: "",
            theme = c.getString(c.getColumnIndexOrThrow(COL_THEME)) ?: "Kuliah",
            priority = c.getInt(c.getColumnIndexOrThrow(COL_PRIORITY)),
            dueDate = c.getString(c.getColumnIndexOrThrow(COL_DUE_DATE)),
            notes = c.getString(c.getColumnIndexOrThrow(COL_NOTES)) ?: "",
            status = c.getString(c.getColumnIndexOrThrow(COL_STATUS)) ?: "pending",
            createdAt = c.getString(c.getColumnIndexOrThrow(COL_CREATED_AT)) ?: "",
            completedAt = cAt,
            syncStatus = c.getString(c.getColumnIndexOrThrow(COL_SYNC_STATUS)) ?: Task.SYNC_STATUS_SYNCED,
            lastSyncedAt = c.getLong(c.getColumnIndexOrThrow(COL_LAST_SYNCED_AT))
        )
    }

    fun getSetting(key: String, defaultVal: String = ""): String {
        val db = readableDatabase
        val c = db.query(TABLE_SETTINGS, arrayOf(COL_VALUE), "$COL_KEY = ?", arrayOf(key), null, null, null)
        return c.use {
            if (it.moveToFirst()) it.getString(0) else defaultVal
        }
    }

    fun setSetting(key: String, value: String) {
        val db = writableDatabase
        val cv = ContentValues().apply {
            put(COL_KEY, key)
            put(COL_VALUE, value)
        }
        db.insertWithOnConflict(TABLE_SETTINGS, null, cv, SQLiteDatabase.CONFLICT_REPLACE)
    }
}
