package com.ferdinand.taskflow.receiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import com.ferdinand.taskflow.sync.TaskSyncManager

class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED ||
            intent.action == Intent.ACTION_MY_PACKAGE_REPLACED ||
            intent.action == "android.intent.action.QUICKBOOT_POWERON"
        ) {
            Log.d("BootReceiver", "Device rebooted / app updated, restoring Mahiru task alarms...")
            AlarmScheduler.rescheduleAllAlarms(context)
            TaskSyncManager.syncQuick(context)
        }
    }
}
