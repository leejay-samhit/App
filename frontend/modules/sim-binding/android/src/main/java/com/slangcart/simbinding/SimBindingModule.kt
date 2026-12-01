package com.slangcart.simbinding

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.util.Base64
import com.google.android.gms.auth.api.phone.SmsRetriever
import com.google.android.gms.common.api.CommonStatusCodes
import com.google.android.gms.common.api.Status
import expo.modules.kotlin.Promise
import android.telephony.SubscriptionManager
import android.telephony.TelephonyManager
import java.security.MessageDigest
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

/**
 * Slangcart SIM-binding readiness (Android only).
 *
 * WHAT IT DOES
 *   Reports whether a usable SIM / eSIM subscription is present, how many
 *   slots are active, and the PUBLIC network codes (MCC/MNC) of the first
 *   active subscription, plus a change signal when subscriptions move.
 *
 * WHAT IT DELIBERATELY DOES NOT DO
 *   • No IMEI / IMSI / ICCID / SIM serial / subscription-id is read or
 *     returned. Those need restricted permissions and are not needed to
 *     answer "is a SIM present?".
 *   • No phone number is read off the SIM — even where the OS would offer
 *     one it is unreliable and is not proof of ownership.
 *   • No SMS is read or sent. The app holds no SMS permission at all.
 *     One-tap verification uses Google's SMS Retriever: Play services hands
 *     this app only the single SMS ending with its own app hash; we pass on
 *     just the 6-digit code, never the message text.
 *
 * WHAT IT PROVES
 *   Presence only. "A SIM is in this handset" is NOT "this number belongs to
 *   this account" — that decision is made by the server after an external
 *   verifier confirms the number.
 */
class SimBindingModule : Module() {

  private var listener: SubscriptionManager.OnSubscriptionsChangedListener? = null
  private var smsReceiver: BroadcastReceiver? = null

  private val context: Context?
    get() = appContext.reactContext

  override fun definition() = ModuleDefinition {
    Name("SimBinding")

    Events("onSubscriptionsChanged", "onSmsRetrieved")

    // 11-char hash Google matches against the end of the verification SMS.
    // Computed from THIS install's signing certificate, so it is always right
    // for the build on the phone (debug, upload or Play-signed).
    Function("getAppHash") {
      appHash()
    }

    // Listens for up to 5 minutes. Resolves true once listening.
    AsyncFunction("startSmsRetriever") { promise: Promise ->
      startRetriever(promise)
    }

    Function("stopSmsRetriever") {
      stopRetriever()
    }

    Function("isSupported") {
      val ctx = context ?: return@Function false
      ctx.packageManager.hasSystemFeature(PackageManager.FEATURE_TELEPHONY)
    }

    Function("hasPermission") {
      val ctx = context ?: return@Function false
      ctx.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) ==
        PackageManager.PERMISSION_GRANTED
    }

    AsyncFunction("getSimStatus") {
      readStatus()
    }

    // Jun 2027 — SIM Binding. One entry per ACTIVE subscription (SIM 1 / SIM 2
    // / eSIM). The subscription id never leaves this function: it is folded
    // into SHA-256(salt|subId|slot|mcc+mnc|carrierId), and the salt is this
    // installation's server-issued device secret, so the value means nothing
    // on any other handset. No IMEI / IMSI / ICCID / phone number is read.
    AsyncFunction("listSubscriptions") { salt: String ->
      val base = readStatus().toMutableMap()
      base["subs"] = readSubs(salt)
      base
    }

    OnStartObserving {
      startObserving()
    }

    OnStopObserving {
      stopObserving()
    }

    OnDestroy {
      stopObserving()
      stopRetriever()
    }
  }

  // ── Core read ──────────────────────────────────────────────────────────
  private fun readStatus(): Map<String, Any?> {
    val ctx = context ?: return result("SIM_STATE_UNKNOWN", detail = "no_context")

    if (!ctx.packageManager.hasSystemFeature(PackageManager.FEATURE_TELEPHONY)) {
      return result("DEVICE_UNSUPPORTED", detail = "no_telephony_hardware")
    }

    val granted = ctx.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) ==
      PackageManager.PERMISSION_GRANTED

    val telephony = ctx.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
      ?: return result("SIM_STATE_UNKNOWN", detail = "no_telephony_service")

    // The coarse SIM state needs no permission at all, so an ABSENT SIM can
    // be reported honestly even when the user refused the permission.
    val simState = telephony.simState
    if (simState == TelephonyManager.SIM_STATE_ABSENT) {
      return result("SIM_ABSENT", permission = granted, detail = "sim_state_absent")
    }

    if (!granted) {
      // We know *something* is in the slot but cannot enumerate it.
      return result("PERMISSION_DENIED", permission = false, detail = "read_phone_state_denied")
    }

    return try {
      val sm = ctx.getSystemService(Context.TELEPHONY_SUBSCRIPTION_SERVICE) as? SubscriptionManager
      val subs = sm?.activeSubscriptionInfoList
      if (subs.isNullOrEmpty()) {
        // Slot populated but no ACTIVE subscription: locked / not provisioned
        // / deactivated eSIM profile. Not the same as "no SIM".
        val state = when (simState) {
          TelephonyManager.SIM_STATE_READY -> "SIM_STATE_UNKNOWN"
          TelephonyManager.SIM_STATE_UNKNOWN -> "SIM_STATE_UNKNOWN"
          else -> "SIM_ABSENT"
        }
        return result(state, permission = true, detail = "no_active_subscription:$simState")
      }

      var hasEsim = false
      var roaming = false
      for (info in subs) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && info.isEmbedded) hasEsim = true
        if (sm.isNetworkRoaming(info.subscriptionId)) roaming = true
      }

      val first = subs[0]
      val mcc: String
      val mnc: String
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
        mcc = first.mccString ?: ""
        mnc = first.mncString ?: ""
      } else {
        @Suppress("DEPRECATION")
        mcc = first.mcc.toString()
        @Suppress("DEPRECATION")
        mnc = first.mnc.toString()
      }

      result(
        state = "SIM_PRESENT",
        permission = true,
        slots = subs.size,
        esim = hasEsim,
        roaming = roaming,
        mcc = mcc,
        mnc = mnc,
        detail = "active_subscriptions:${subs.size}",
      )
    } catch (e: SecurityException) {
      // OEM builds can refuse enumeration even with the permission granted.
      result("PERMISSION_DENIED", permission = granted, detail = "security_exception")
    } catch (e: Exception) {
      result("SIM_STATE_UNKNOWN", permission = granted, detail = "read_failed")
    }
  }

  private fun readSubs(salt: String): List<Map<String, Any?>> {
    val ctx = context ?: return emptyList()
    if (salt.length < 16) return emptyList()
    if (ctx.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) != PackageManager.PERMISSION_GRANTED) {
      return emptyList()
    }
    return try {
      val sm = ctx.getSystemService(Context.TELEPHONY_SUBSCRIPTION_SERVICE) as? SubscriptionManager
        ?: return emptyList()
      val subs = sm.activeSubscriptionInfoList ?: return emptyList()
      subs.map { info ->
        val mcc: String
        val mnc: String
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
          mcc = info.mccString ?: ""
          mnc = info.mncString ?: ""
        } else {
          @Suppress("DEPRECATION")
          mcc = info.mcc.toString()
          @Suppress("DEPRECATION")
          mnc = info.mnc.toString()
        }
        val carrierId = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) info.carrierId else -1
        val esim = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && info.isEmbedded
        val material = "$salt|${info.subscriptionId}|${info.simSlotIndex}|$mcc$mnc|$carrierId"
        val digest = MessageDigest.getInstance("SHA-256").digest(material.toByteArray(Charsets.UTF_8))
        mapOf(
          "slot_index" to info.simSlotIndex,
          "sim_fp" to digest.joinToString("") { "%02x".format(it) },
          "carrier" to (info.carrierName?.toString() ?: info.displayName?.toString() ?: ""),
          "mcc" to mcc,
          "mnc" to mnc,
          "is_esim" to esim,
        )
      }
    } catch (e: Exception) {
      emptyList()
    }
  }

  private fun result(
    state: String,
    permission: Boolean = false,
    slots: Int = 0,
    esim: Boolean = false,
    roaming: Boolean = false,
    mcc: String = "",
    mnc: String = "",
    detail: String = "",
  ): Map<String, Any?> = mapOf(
    "state" to state,
    "permissionGranted" to permission,
    "slotCount" to slots,
    "hasEsim" to esim,
    "isRoaming" to roaming,
    // Public network codes only — these identify a CARRIER, never a person.
    "mcc" to mcc,
    "mnc" to mnc,
    "apiLevel" to Build.VERSION.SDK_INT,
    "detail" to detail,
  )

  // ── SMS Retriever ──────────────────────────────────────────────────────
  private fun appHash(): String {
    val ctx = context ?: return ""
    return try {
      val pkg = ctx.packageName
      val sig = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
        val info = ctx.packageManager.getPackageInfo(pkg, PackageManager.GET_SIGNING_CERTIFICATES)
        info.signingInfo?.apkContentsSigners?.firstOrNull()
      } else {
        @Suppress("DEPRECATION")
        ctx.packageManager.getPackageInfo(pkg, PackageManager.GET_SIGNATURES).signatures?.firstOrNull()
      } ?: return ""
      val md = MessageDigest.getInstance("SHA-256")
      md.update("$pkg ${sig.toCharsString()}".toByteArray(Charsets.UTF_8))
      val nine = md.digest().copyOfRange(0, 9)
      Base64.encodeToString(nine, Base64.NO_PADDING or Base64.NO_WRAP).substring(0, 11)
    } catch (e: Exception) {
      ""
    }
  }

  private fun startRetriever(promise: Promise) {
    val app = context?.applicationContext ?: run { promise.resolve(false); return }
    stopRetriever()
    val r = object : BroadcastReceiver() {
      override fun onReceive(c: Context?, intent: Intent?) {
        if (intent?.action != SmsRetriever.SMS_RETRIEVED_ACTION) return
        val extras = intent.extras ?: return
        val status: Status? = if (Build.VERSION.SDK_INT >= 33) {
          extras.getParcelable(SmsRetriever.EXTRA_STATUS, Status::class.java)
        } else {
          @Suppress("DEPRECATION")
          extras.get(SmsRetriever.EXTRA_STATUS) as? Status
        }
        try {
          when (status?.statusCode) {
            CommonStatusCodes.SUCCESS -> {
              val msg = extras.getString(SmsRetriever.EXTRA_SMS_MESSAGE) ?: ""
              val code = Regex("(?<!\\d)(\\d{6})(?!\\d)").find(msg)?.groupValues?.get(1) ?: ""
              sendEvent("onSmsRetrieved", mapOf("status" to if (code.isEmpty()) "no_code" else "ok", "code" to code))
            }
            CommonStatusCodes.TIMEOUT -> sendEvent("onSmsRetrieved", mapOf("status" to "timeout", "code" to ""))
            else -> sendEvent("onSmsRetrieved", mapOf("status" to "error", "code" to ""))
          }
        } catch (e: Exception) {
          // Never crash from a system broadcast.
        }
        stopRetriever()
      }
    }
    try {
      val filter = IntentFilter(SmsRetriever.SMS_RETRIEVED_ACTION)
      if (Build.VERSION.SDK_INT >= 33) {
        app.registerReceiver(r, filter, SmsRetriever.SEND_PERMISSION, null, Context.RECEIVER_EXPORTED)
      } else {
        app.registerReceiver(r, filter, SmsRetriever.SEND_PERMISSION, null)
      }
      smsReceiver = r
      SmsRetriever.getClient(app).startSmsRetriever()
        .addOnSuccessListener { promise.resolve(true) }
        .addOnFailureListener { stopRetriever(); promise.resolve(false) }
    } catch (e: Exception) {
      stopRetriever()
      promise.resolve(false)
    }
  }

  private fun stopRetriever() {
    val r = smsReceiver ?: return
    smsReceiver = null
    try {
      context?.applicationContext?.unregisterReceiver(r)
    } catch (e: Exception) {
      // Already unregistered.
    }
  }

  // ── Change observation ─────────────────────────────────────────────────
  private fun startObserving() {
    val ctx = context ?: return
    if (listener != null) return
    val sm = ctx.getSystemService(Context.TELEPHONY_SUBSCRIPTION_SERVICE) as? SubscriptionManager
      ?: return
    val l = object : SubscriptionManager.OnSubscriptionsChangedListener() {
      override fun onSubscriptionsChanged() {
        // Fires on SIM insert/removal, eSIM profile switch and carrier
        // changes. The payload is the full fresh reading so JS can send one
        // re-verification straight away.
        try {
          sendEvent("onSubscriptionsChanged", readStatus())
        } catch (e: Exception) {
          // Never crash the app from a system callback.
        }
      }
    }
    listener = l
    try {
      sm.addOnSubscriptionsChangedListener(l)
    } catch (e: Exception) {
      listener = null
    }
  }

  private fun stopObserving() {
    val ctx = context ?: return
    val l = listener ?: return
    listener = null
    try {
      val sm = ctx.getSystemService(Context.TELEPHONY_SUBSCRIPTION_SERVICE) as? SubscriptionManager
      sm?.removeOnSubscriptionsChangedListener(l)
    } catch (e: Exception) {
      // Nothing to do — the listener is already gone.
    }
  }
}
