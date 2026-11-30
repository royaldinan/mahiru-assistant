package com.ferdinand.taskflow.sync

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.ferdinand.taskflow.data.Task
import com.ferdinand.taskflow.data.TaskDatabaseHelper
import com.ferdinand.taskflow.receiver.AlarmScheduler
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

object TaskSyncManager {

    private const val TAG = "TaskSyncManager"
    const val KEY_SERVER_URL = "server_url"
    const val DEFAULT_SERVER_URL = "https://ferxan.tailc4e1ca.ts.net"
    const val FALLBACK_SERVER_URL = "http://100.89.31.33:8000"

    private val executor = Executors.newSingleThreadExecutor()

    fun getServerUrl(context: Context): String {
        val db = TaskDatabaseHelper(context)
        val saved = db.getSetting(KEY_SERVER_URL, "")
        return if (saved.isNotEmpty()) saved else DEFAULT_SERVER_URL
    }

    fun setServerUrl(context: Context, url: String) {
        val db = TaskDatabaseHelper(context)
        var clean = url.trim()
        if (clean.endsWith("/")) {
            clean = clean.substring(0, clean.length - 1)
        }
        db.setSetting(KEY_SERVER_URL, clean)
    }

    fun syncQuick(context: Context) {
        sync(context, null) { success, msg, _ ->
            Log.d(TAG, "Quick sync completed: success=$success, msg=$msg")
        }
    }

    fun sync(
        context: Context,
        customUrl: String? = null,
        onComplete: (Boolean, String, Int) -> Unit
    ) {
        executor.execute {
            val db = TaskDatabaseHelper(context)
            var baseUrl = customUrl ?: getServerUrl(context)
            if (baseUrl.endsWith("/")) {
                baseUrl = baseUrl.substring(0, baseUrl.length - 1)
            }

            var success = false
            var message = ""
            var syncedCount = 0

            try {
                // 1. Dorong perubahan lokal yang tertunda ke server (PUSH)
                pushPendingChanges(db, baseUrl)

                // 2. Ambil data terbaru dari server laptop (PULL)
                val serverTasks = fetchServerTasks(baseUrl)
                if (serverTasks != null) {
                    db.upsertFromServer(serverTasks)
                    syncedCount = serverTasks.size

                    // 3. Jadwalkan ulang notifikasi exact alarm
                    AlarmScheduler.rescheduleAllAlarms(context)

                    val now = System.currentTimeMillis()
                    db.setSetting("last_sync_timestamp", now.toString())
                    db.setSetting("last_sync_status", "ONLINE")

                    success = true
                    message = "Berhasil sinkronisasi $syncedCount tugas dari laptop! 🌸"
                } else {
                    db.setSetting("last_sync_status", "OFFLINE")
                    message = "Server laptop offline. Menggunakan data tersimpan di HP."
                }
            } catch (e: Exception) {
                Log.w(TAG, "Sync attempt error: ${e.message}")
                db.setSetting("last_sync_status", "OFFLINE")
                message = "Laptop offline atau di luar jaringan: ${e.localizedMessage ?: "Tidak dapat terhubung"}"
            }

            Handler(Looper.getMainLooper()).post {
                onComplete(success, message, syncedCount)
            }
        }
    }

    private fun pushPendingChanges(db: TaskDatabaseHelper, baseUrl: String) {
        val pending = db.getPendingSyncTasks()
        if (pending.isEmpty()) return

        Log.d(TAG, "Pushing ${pending.size} pending local mutations to server")

        for (task in pending) {
            try {
                when (task.syncStatus) {
                    Task.SYNC_STATUS_PENDING_INSERT -> {
                        val payload = JSONObject().apply {
                            put("title", task.title)
                            put("keperluan", task.keperluan)
                            put("theme", task.theme)
                            put("priority", task.priority)
                            put("due_date", task.dueDate)
                            put("notes", task.notes)
                            put("remind_wa", false)
                            put("remind_discord", false)
                        }
                        val res = httpPost("$baseUrl/api/tasks", payload.toString())
                        if (res != null) {
                            val resObj = JSONObject(res)
                            val serverId = resObj.optInt("id", 0)
                            if (serverId > 0) {
                                db.markSynced(task.id, serverId)
                            }
                        }
                    }

                    Task.SYNC_STATUS_PENDING_UPDATE -> {
                        if (task.serverId != null && task.serverId > 0) {
                            val payload = JSONObject().apply {
                                put("status", task.status)
                                put("title", task.title)
                                put("keperluan", task.keperluan)
                                put("priority", task.priority)
                                put("due_date", task.dueDate)
                            }
                            val res = httpPut("$baseUrl/api/tasks/${task.serverId}", payload.toString())
                            if (res != null) {
                                db.markSynced(task.id, task.serverId)
                            }
                        } else {
                            // Belum ada di server, buat baru di server dengan status terbarunya
                            val payload = JSONObject().apply {
                                put("title", task.title)
                                put("keperluan", task.keperluan)
                                put("theme", task.theme)
                                put("priority", task.priority)
                                put("due_date", task.dueDate)
                                put("notes", task.notes)
                                put("remind_wa", false)
                                put("remind_discord", false)
                            }
                            val res = httpPost("$baseUrl/api/tasks", payload.toString())
                            if (res != null) {
                                val resObj = JSONObject(res)
                                val serverId = resObj.optInt("id", 0)
                                if (serverId > 0) {
                                    db.markSynced(task.id, serverId)
                                    // Update status di server jika statusnya completed
                                    if (task.status == Task.STATUS_COMPLETED) {
                                        val statusPayload = JSONObject().apply { put("status", Task.STATUS_COMPLETED) }
                                        httpPut("$baseUrl/api/tasks/$serverId", statusPayload.toString())
                                    }
                                }
                            }
                        }
                    }

                    Task.SYNC_STATUS_PENDING_DELETE -> {
                        if (task.serverId != null && task.serverId > 0) {
                            val resCode = httpDelete("$baseUrl/api/tasks/${task.serverId}")
                            if (resCode in 200..299 || resCode == 404) {
                                db.purgeDeleted(task.id)
                            }
                        } else {
                            db.purgeDeleted(task.id)
                        }
                    }
                }
            } catch (e: Exception) {
                Log.w(TAG, "Error pushing task ${task.id}: ${e.message}")
            }
        }
    }

    private fun fetchServerTasks(baseUrl: String): List<Task>? {
        val responseText = httpGet("$baseUrl/api/tasks") ?: return null
        val tasks = mutableListOf<Task>()
        val array = JSONArray(responseText)

        for (i in 0 until array.length()) {
            val obj = array.getJSONObject(i)
            val id = obj.optInt("id", 0)
            val title = obj.optString("title", "")
            val keperluan = obj.optString("keperluan", "")
            val theme = obj.optString("theme", "Kuliah")
            val priority = obj.optInt("priority", 2)
            val dueDate = obj.optString("due_date", "")
            val notes = obj.optString("notes", "")
            val status = obj.optString("status", "pending")
            val createdAt = obj.optString("created_at", "")
            val completedAt = if (obj.has("completed_at") && !obj.isNull("completed_at")) obj.optString("completed_at") else null

            if (title.isNotEmpty() && dueDate.isNotEmpty()) {
                tasks.add(
                    Task(
                        id = 0,
                        serverId = id,
                        title = title,
                        keperluan = keperluan,
                        theme = theme,
                        priority = priority,
                        dueDate = dueDate,
                        notes = notes,
                        status = status,
                        createdAt = createdAt,
                        completedAt = completedAt,
                        syncStatus = Task.SYNC_STATUS_SYNCED
                    )
                )
            }
        }
        return tasks
    }

    private fun httpGet(urlStr: String): String? {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(urlStr)
            conn = url.openConnection() as HttpURLConnection
            conn.connectTimeout = 4000
            conn.readTimeout = 5000
            conn.requestMethod = "GET"
            conn.setRequestProperty("User-Agent", "MahiruAndroidNative/2.0")
            conn.setRequestProperty("Accept", "application/json")

            if (conn.responseCode in 200..299) {
                val reader = BufferedReader(InputStreamReader(conn.inputStream))
                val sb = java.lang.StringBuilder()
                var line: String?
                while (reader.readLine().also { line = it } != null) {
                    sb.append(line)
                }
                reader.close()
                sb.toString()
            } else {
                null
            }
        } catch (e: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    private fun httpPost(urlStr: String, jsonBody: String): String? {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(urlStr)
            conn = url.openConnection() as HttpURLConnection
            conn.connectTimeout = 4000
            conn.readTimeout = 5000
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.setRequestProperty("User-Agent", "MahiruAndroidNative/2.0")

            val writer = OutputStreamWriter(conn.outputStream, "UTF-8")
            writer.write(jsonBody)
            writer.flush()
            writer.close()

            if (conn.responseCode in 200..299) {
                val reader = BufferedReader(InputStreamReader(conn.inputStream))
                val sb = java.lang.StringBuilder()
                var line: String?
                while (reader.readLine().also { line = it } != null) {
                    sb.append(line)
                }
                reader.close()
                sb.toString()
            } else {
                null
            }
        } catch (e: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    private fun httpPut(urlStr: String, jsonBody: String): String? {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(urlStr)
            conn = url.openConnection() as HttpURLConnection
            conn.connectTimeout = 4000
            conn.readTimeout = 5000
            conn.requestMethod = "PUT"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.setRequestProperty("User-Agent", "MahiruAndroidNative/2.0")

            val writer = OutputStreamWriter(conn.outputStream, "UTF-8")
            writer.write(jsonBody)
            writer.flush()
            writer.close()

            if (conn.responseCode in 200..299) {
                val reader = BufferedReader(InputStreamReader(conn.inputStream))
                val sb = java.lang.StringBuilder()
                var line: String?
                while (reader.readLine().also { line = it } != null) {
                    sb.append(line)
                }
                reader.close()
                sb.toString()
            } else {
                null
            }
        } catch (e: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    private fun httpDelete(urlStr: String): Int {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(urlStr)
            conn = url.openConnection() as HttpURLConnection
            conn.connectTimeout = 4000
            conn.readTimeout = 5000
            conn.requestMethod = "DELETE"
            conn.setRequestProperty("User-Agent", "MahiruAndroidNative/2.0")
            conn.responseCode
        } catch (e: Exception) {
            -1
        } finally {
            conn?.disconnect()
        }
    }
}
