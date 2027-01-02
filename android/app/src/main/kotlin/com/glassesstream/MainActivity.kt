package com.glassesstream

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.ColorStateList
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.SurfaceTexture
import android.graphics.Bitmap
import android.graphics.drawable.GradientDrawable
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.audiofx.LoudnessEnhancer
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.text.InputType
import android.util.Log
import android.view.Gravity
import android.view.Surface
import android.view.TextureView
import android.view.View
import android.widget.*
import androidx.appcompat.app.AppCompatActivity
import androidx.cardview.widget.CardView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.glassesstream.model.Settings
import com.glassesstream.util.SettingsManager
import com.google.android.material.button.MaterialButton
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.Job
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.resume
import kotlinx.coroutines.CancellableContinuation
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.io.ByteArrayOutputStream
import java.util.Locale

class MainActivity : AppCompatActivity() {
    companion object {
        const val EXTRA_NAVIGATION = "com.glassesstream.NAVIGATION"
    }

    private lateinit var statusText: TextView
    private lateinit var cameraStatusText: TextView
    private lateinit var frameCountText: TextView
    private lateinit var imuCountText: TextView
    private lateinit var backendSpeechStatus: TextView
    private lateinit var agentReplyText: TextView
    private lateinit var listenButton: MaterialButton
    private lateinit var advancedControls: LinearLayout
    private lateinit var homeScroll: ScrollView
    private lateinit var sidebar: AppSidebar
    // Control Room is an overlay page, not another Activity: Home keeps running underneath.
    private lateinit var controlRoomPage: LinearLayout
    private lateinit var controlRoomStatus: TextView
    private var controlRoomWeb: android.webkit.WebView? = null
    private var controlRoomLoadedHost: String? = null
    private var controlRoomFailed = false
    private val backendHandler = Handler(Looper.getMainLooper())
    private lateinit var manager: WearablesManager
    private lateinit var cameraManager: CameraManager
    private lateinit var settingsManager: SettingsManager
    private lateinit var voiceInvocations: VoiceInvocationsManager
    private lateinit var speechManager: SpeechManager
    private lateinit var transcriptUplink: com.glassesstream.uplink.TranscriptUplink
    private lateinit var transcriptCue: TranscriptFeedbackTone
    private val conversationGate = com.glassesstream.uplink.ConversationGate()
    private var waitingCueJob: Job? = null
    private val transcriptPreferences by lazy { getSharedPreferences("voice_transport", MODE_PRIVATE) }
    private var backendSpeechOnPhone = false
    private var transcriptMode = true
    private var sdkInitialized = false
    private var listenRequested = false
    private lateinit var wakePreview: TextureView
    private var wakePreviewSurface: Surface? = null

    private suspend fun captureWakeFrame(): ByteArray? {
        if (::wakePreview.isInitialized && wakePreview.isAvailable &&
            cameraManager.isCameraStreaming) {
            val bitmap = wakePreview.getBitmap(480, 640)
            if (bitmap != null) {
                return ByteArrayOutputStream().use { output ->
                    bitmap.compress(Bitmap.CompressFormat.JPEG, 65, output)
                    output.toByteArray().takeIf { it.size <= 180_000 }
                }
            }
        }
        return cameraManager.captureWakePhoto()
    }
    private var feedbackSpeech: TextToSpeech? = null
    private var feedbackSpeechReady = false
    private val backendPlayers = mutableMapOf<String, MediaPlayer>()
    private val backendEnhancers = mutableMapOf<String, LoudnessEnhancer>()
    private val backendPlaybackTimeouts = mutableMapOf<String, Runnable>()
    private val backendMessageLengths = mutableMapOf<String, Int>()
    private val backendDirectSpeech = mutableMapOf<String, String>()
    private val backendReplyReceivedAt = mutableMapOf<String, Long>()
    private val backendFirstAudioLogged = mutableSetOf<String>()
    private val backendFirstWordLogged = mutableSetOf<String>()
    private val backendPhoneRequests = mutableSetOf<String>()
    private val backendProgressRequests = mutableSetOf<String>()
    private var backendSpokenText = ""
    private val backendScoRequests = mutableSetOf<String>()
    private val backendWaitingForSco = mutableMapOf<String, Runnable>()
    private var backendScoConnected = false
    private var backendPreviousAudioMode: Int? = null
    private var backendScoReleaseTask: Runnable? = null
    private val backendScoReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            backendScoConnected = intent.getIntExtra(
                AudioManager.EXTRA_SCO_AUDIO_STATE, AudioManager.SCO_AUDIO_STATE_DISCONNECTED
            ) == AudioManager.SCO_AUDIO_STATE_CONNECTED
            if (backendScoConnected) {
                val ready = backendWaitingForSco.toMap()
                backendWaitingForSco.clear()
                ready.forEach { (id, fallback) ->
                    backendHandler.removeCallbacks(fallback)
                    playBackendSpeech(id)
                }
            }
        }
    }

    private lateinit var serverHostInput: TextInputEditText
    private lateinit var wsTokenInput: TextInputEditText

    private val REQUIRED_PERMISSIONS = arrayOf(
        Manifest.permission.BLUETOOTH_CONNECT,
        Manifest.permission.CAMERA,
        Manifest.permission.RECORD_AUDIO,
        Manifest.permission.INTERNET
    )

    private var permissionContinuation: CancellableContinuation<PermissionStatus>? = null
    private val permissionMutex = Mutex()
    private val permissionsResultLauncher =
        registerForActivityResult(Wearables.RequestPermissionContract()) { result ->
            val permissionStatus = result.getOrDefault(PermissionStatus.Denied)
            permissionContinuation?.resume(permissionStatus)
            permissionContinuation = null
        }

    suspend fun requestWearablesPermission(permission: Permission): PermissionStatus {
        return permissionMutex.withLock {
            suspendCancellableCoroutine { continuation ->
                permissionContinuation = continuation
                continuation.invokeOnCancellation { permissionContinuation = null }
                permissionsResultLauncher.launch(permission)
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setTheme(R.style.AppTheme)
        registerReceiver(backendScoReceiver, IntentFilter(AudioManager.ACTION_SCO_AUDIO_STATE_UPDATED))

        settingsManager = SettingsManager(this)
        backendSpeechOnPhone = transcriptPreferences.getBoolean("backend_speech_on_phone", false)
        manager = WearablesManager(this, lifecycleScope)
        cameraManager = CameraManager(this, lifecycleScope, Settings.DEFAULT)
        transcriptMode = true
        cameraManager.setTranscriptMode(transcriptMode)

        lifecycleScope.launch {
            val loadedSettings = settingsManager.settingsFlow.first()
            if (loadedSettings.serverHost.isNotEmpty()) {
                cameraManager.updateSettings(loadedSettings)
                android.util.Log.i("MainActivity", "Settings loaded and applied: host=${loadedSettings.serverHost.take(20)}")
            } else {
                android.util.Log.i("MainActivity", "No saved settings found, using defaults")
            }
        }

        val voiceStatus = TextView(this).apply { text = "Ready to listen" }
        val transcriptStatus = TextView(this).apply { text = "No transcript sent yet" }
        val transcriptionText = TextView(this).apply { text = "No speech heard yet" }
        val commandFeedback = TextView(this).apply { text = "" }
        val voiceStreamStatus = TextView(this).apply { text = "Media stream idle" }
        backendSpeechStatus = TextView(this).apply { text = "Audio ready when connected" }
        feedbackSpeech = TextToSpeech(this) { status ->
            feedbackSpeechReady = status == TextToSpeech.SUCCESS
            if (feedbackSpeechReady) {
                feedbackSpeech?.language = Locale.getDefault()
                val embeddedVoice = feedbackSpeech?.voices?.firstOrNull {
                    !it.isNetworkConnectionRequired && it.locale.language == Locale.getDefault().language
                }
                if (embeddedVoice != null) {
                    feedbackSpeech?.setVoice(embeddedVoice)
                    Log.i("BackendSpeech", "Using embedded TTS voice ${embeddedVoice.name}")
                } else {
                    Log.w("BackendSpeech", "No embedded TTS voice for ${Locale.getDefault().language}")
                }
                lifecycleScope.launch(Dispatchers.IO) {
                    Log.i("BackendSpeech", "TTS warmup starting")
                    val warmup = feedbackSpeech?.synthesizeToFile(
                        "Ready", Bundle.EMPTY, File(cacheDir, "backend-tts-warmup.wav"), "warmup"
                    )
                    Log.i("BackendSpeech", "TTS warmup queued=$warmup")
                }
            }
        }
        feedbackSpeech?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String) {
                if (utteranceId == "warmup" || utteranceId.startsWith("backend:")) {
                    Log.i("BackendSpeech", "TTS started for $utteranceId")
                }
            }
            override fun onAudioAvailable(utteranceId: String, audio: ByteArray) {
                if (!utteranceId.startsWith("backend:")) return
                val id = utteranceId.removePrefix("backend:")
                runOnUiThread {
                    if (id in backendReplyReceivedAt && backendFirstAudioLogged.add(id)) {
                        logBackendSpeechElapsed(id, "First TTS audio chunk")
                    }
                }
            }
            override fun onRangeStart(utteranceId: String, start: Int, end: Int, frame: Int) {
                if (!utteranceId.startsWith("backend:") || start != 0) return
                val id = utteranceId.removePrefix("backend:")
                runOnUiThread {
                    if (id in backendReplyReceivedAt && backendFirstWordLogged.add(id)) {
                        logBackendSpeechElapsed(id, "First word playback callback")
                    }
                }
            }
            override fun onDone(utteranceId: String) {
                if (utteranceId == "warmup") {
                    File(cacheDir, "backend-tts-warmup.wav").delete()
                    Log.i("BackendSpeech", "TTS warmup completed")
                    return
                }
                if (utteranceId.startsWith("backend:")) {
                    runOnUiThread {
                        val id = utteranceId.removePrefix("backend:")
                        if (id in backendDirectSpeech) {
                            logBackendSpeechElapsed(id, "Direct playback completed")
                            finishBackendSpeech(id, true)
                        } else if (id in backendPhoneRequests) {
                            logBackendSpeechElapsed(id, "File synthesis completed")
                            playBackendSpeech(id)
                        }
                    }
                }
            }
            override fun onError(utteranceId: String) {
                if (utteranceId == "warmup") {
                    File(cacheDir, "backend-tts-warmup.wav").delete()
                    Log.w("BackendSpeech", "TTS warmup failed")
                    return
                }
                if (utteranceId.startsWith("backend:")) {
                    Log.e("BackendSpeech", "Synthesis failed")
                    runOnUiThread { finishBackendSpeech(utteranceId.removePrefix("backend:"), false) }
                }
            }
        })
        cameraManager.onControlStatus = { status ->
            runOnUiThread { backendSpeechStatus.text = status }
        }
        lateinit var speakReply: (String, String, Boolean, Int) -> Unit
        speakReply = { id, text, final, waits ->
            if (conversationGate.isUserSpeaking() && waits < 24) {
                // Let the wearer finish; the laptop allows 45 seconds for playback to be confirmed.
                backendHandler.postDelayed({ speakReply(id, text, final, waits + 1) }, 250)
            } else run speak@{
                backendSpokenText = text
                if (!final) backendProgressRequests.add(id)
                conversationGate.onReplyStarted()
                updateWaitingCue()
                backendReplyReceivedAt[id] = SystemClock.elapsedRealtime()
                Log.i("BackendSpeech", "Reply received id=$id length=${text.length}")
                if (::agentReplyText.isInitialized) agentReplyText.text = text
                val audioManager = getSystemService(AudioManager::class.java)
                val bluetoothOutput = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any {
                    it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                        it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                }
                val playOnPhone = backendSpeechOnPhone
                if (!feedbackSpeechReady || (!playOnPhone && !bluetoothOutput)) {
                    backendSpeechStatus.text = "Backend speech unavailable: output or TTS missing"
                    finishBackendSpeech(id, false)
                } else {
                    if (playOnPhone) backendPhoneRequests.add(id)
                    if (!playOnPhone && cameraManager.isCameraStreaming) {
                        try {
                            backendScoReleaseTask?.let { backendHandler.removeCallbacks(it) }
                            backendScoReleaseTask = null
                            if (backendPreviousAudioMode == null) {
                                backendScoConnected = false
                                backendPreviousAudioMode = audioManager.mode
                                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                                audioManager.startBluetoothSco()
                                audioManager.isBluetoothScoOn = true
                            }
                            backendScoRequests.add(id)
                        } catch (error: Exception) {
                            Log.e("BackendSpeech", "Could not start glasses call audio", error)
                            if (backendPreviousAudioMode != null && backendScoRequests.isEmpty()) {
                                restoreBackendAudioRoute()
                            }
                            finishBackendSpeech(id, false)
                            return@speak
                        }
                    }
                    if (playOnPhone) {
                        backendMessageLengths[id] = text.length
                        val result = feedbackSpeech?.synthesizeToFile(
                            text, Bundle.EMPTY, backendSpeechFile(id), "backend:$id"
                        )
                        backendSpeechStatus.text = "Preparing backend message"
                        if (result != TextToSpeech.SUCCESS) finishBackendSpeech(id, false)
                    } else {
                        backendDirectSpeech[id] = text
                        playWhenScoReady(id)
                    }
                }
            }
        }
        cameraManager.onSpeakRequest = { id, text, final ->
            runOnUiThread { speakReply(id, text, final, 0) }
        }
        val handleVoiceCommand: (VoiceCommand) -> Unit = { command ->
            val feedback = when (command) {
                VoiceCommand.DISCONNECT -> {
                    stopListening()
                    cameraManager.stopSession()
                    "Disconnect heard. Glasses session stopped."
                }
                VoiceCommand.STOP_STREAMING -> {
                    cameraManager.stopStreaming()
                    "Stop streaming heard. Stream stopped."
                }
                VoiceCommand.STOP_AUDIO -> {
                    if (cameraManager.stopVoiceStream()) {
                        transcriptUplink.enabled = true
                        "Stop voice stream heard. Voice capture and upload stopped."
                    } else {
                        "Stop voice stream heard. No voice stream was active."
                    }
                }
                VoiceCommand.STOP_VIDEO -> {
                    if (cameraManager.stopCameraStream()) {
                        "Stop camera stream heard. Camera upload stopped."
                    } else {
                        "Stop camera stream heard. No camera stream was active."
                    }
                }
                VoiceCommand.START_AUDIO -> {
                    cameraManager.startVoiceStream()
                    "Start voice stream heard. Checking glasses and backend."
                }
                VoiceCommand.START_VIDEO, VoiceCommand.START_AUDIO_VIDEO -> {
                    cameraManager.startCameraVoiceStream()
                    "Start camera stream heard. Checking glasses and backend."
                }
                VoiceCommand.UNKNOWN -> ""
            }
            if (feedback.isNotEmpty()) {
                commandFeedback.text = feedback
                Toast.makeText(this, feedback, Toast.LENGTH_SHORT).show()
                speakFeedback(feedback)
            }
        }
        val localStreamCommand: (VoiceCommand) -> Boolean = { command ->
            command == VoiceCommand.START_VIDEO || command == VoiceCommand.START_AUDIO ||
                command == VoiceCommand.STOP_VIDEO || command == VoiceCommand.STOP_AUDIO
        }
        val commandClassifier = VoiceCommandClassifier()
        transcriptCue = TranscriptFeedbackTone(this, lifecycleScope)
        transcriptUplink = com.glassesstream.uplink.TranscriptUplink(
            lifecycleScope,
            onStatus = {
                transcriptStatus.text = it
                if (it.startsWith("Transcript upload failed") ||
                    it.startsWith("Old transcript discarded")) {
                    conversationGate.close()
                    updateWaitingCue()
                }
            },
            onDelivered = { transcriptCue.play() },
            onConversationClosed = {
                conversationGate.close()
                updateWaitingCue()
                backendSpeechStatus.text = "Conversation ended. Say Hey Glasses to begin again."
            },
        ).also { it.enabled = true }
        speechManager = SpeechManager(
            lifecycleScope,
            { voiceStatus.text = it },
            { transcript, isFinal ->
                if (transcript.isNotBlank()) {
                    android.util.Log.i("GlassesTranscript", "source=dat final=$isFinal text=$transcript")
                    transcriptionText.text = if (isFinal) "Heard: $transcript" else "Hearing: $transcript"
                    if (backendReplyReceivedAt.isNotEmpty() && conversationGate.shouldInterrupt(
                            transcript, backendSpokenText, backendSpeechOnPhone)) {
                        interruptBackendSpeech()
                    }
                    val activated = if (isFinal) conversationGate.acceptFinal(transcript) else {
                        conversationGate.onPartial(transcript)
                        null
                    }
                    updateWaitingCue()
                    // Transcript mode keeps DAT as the command source even during media upload.
                    // Audio mode leaves command transcription to the laptop.
                    if (isFinal && activated != null && cameraManager.isVoiceUploading &&
                        !transcriptMode) {
                        conversationGate.close()
                    } else if (isFinal && activated != null &&
                        !localStreamCommand(commandClassifier.classify(transcript))) {
                        lifecycleScope.launch {
                            val host = settingsManager.settingsFlow.first().serverHost
                            val id = transcriptUplink.sendActivated(host, activated) ?: run {
                                conversationGate.close()
                                return@launch
                            }
                            val frame = withTimeoutOrNull(4_000) { captureWakeFrame() }
                            Log.i("WakePhoto", "Wake frame bytes=${frame?.size ?: 0}")
                            if (frame != null) transcriptUplink.sendFrame(host, id, frame)
                        }
                    }
                }
            },
            onCommand = { if (localStreamCommand(it)) handleVoiceCommand(it) },
            onSessionReady = { cameraManager.startListeningPreview() },
        )
        transcriptUplink.enabled = true
        cameraManager.onVoiceCommand = handleVoiceCommand
        cameraManager.onStreamingTranscription = { transcript, isFinal ->
            if (transcript.isNotBlank()) {
                android.util.Log.i("GlassesTranscript", "source=stream final=$isFinal text=$transcript")
            }
            transcriptionText.text = if (isFinal) "Heard: $transcript" else "Hearing: $transcript"
        }
        voiceInvocations = VoiceInvocationsManager(lifecycleScope) {
            voiceStatus.text = "App invocation received. Connecting to glasses..."
            requestListening()
        }
        voiceInvocations.handleIntent(intent)
        homeScroll = ScrollView(this).apply {
            isFillViewport = true
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.background))
        }
        val home = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dpToPx(20), dpToPx(8), dpToPx(20), dpToPx(32))
        }
        homeScroll.addView(home)

        home.addView(createCard("Ready when you are") {
            addView(TextView(context).apply {
                text = "Say Hey Glasses to begin. Follow up without repeating it. A photo goes with each request."
                textSize = 14f
                setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
            })
            voiceStatus.textSize = 14f
            voiceStatus.setTextColor(ContextCompat.getColor(context, R.color.primary))
            addView(voiceStatus)
            listenButton = createMaterialButton("Start listening", R.color.primary) {
                if (listenRequested) {
                    stopListening()
                    cameraManager.stopSession()
                    voiceStatus.text = "Ready to listen"
                } else {
                    lifecycleScope.launch {
                        val microphoneStatus =
                            Wearables.checkPermissionStatus(Permission.MICROPHONE).getOrNull()
                        if (microphoneStatus == null) {
                            requestListening()
                            return@launch
                        }
                        val microphoneGranted = microphoneStatus == PermissionStatus.Granted ||
                            requestWearablesPermission(Permission.MICROPHONE) == PermissionStatus.Granted
                        if (microphoneGranted) {
                            val cameraPermission = Wearables.checkPermissionStatus(Permission.CAMERA)
                            if (cameraPermission.getOrNull() != null &&
                                cameraPermission.getOrNull() != PermissionStatus.Granted
                            ) {
                                requestWearablesPermission(Permission.CAMERA)
                            }
                            transcriptionText.text = "Waiting for speech..."
                            requestListening()
                        } else {
                            voiceStatus.text = "Allow microphone access in Meta AI, then try again."
                        }
                    }
                }
            }
            addView(listenButton)
        })

        home.addView(createCard("Play replies on") {
            val speechOutputGroup = RadioGroup(context).apply { orientation = RadioGroup.HORIZONTAL }
            val glassesOption = RadioButton(context).apply {
                id = View.generateViewId()
                text = "Glasses"
            }
            val phoneOption = RadioButton(context).apply {
                id = View.generateViewId()
                text = "Phone"
            }
            speechOutputGroup.addView(glassesOption)
            speechOutputGroup.addView(phoneOption)
            speechOutputGroup.check(if (backendSpeechOnPhone) phoneOption.id else glassesOption.id)
            speechOutputGroup.setOnCheckedChangeListener { _, checkedId ->
                backendSpeechOnPhone = checkedId == phoneOption.id
                transcriptPreferences.edit().putBoolean("backend_speech_on_phone", backendSpeechOnPhone).apply()
            }
            addView(speechOutputGroup)
        })

        wakePreview = TextureView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT
            )
            isOpaque = false
            surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                override fun onSurfaceTextureAvailable(texture: SurfaceTexture, width: Int, height: Int) {
                    texture.setDefaultBufferSize(480, 640)
                    wakePreviewSurface = Surface(texture)
                    cameraManager.setSurface(wakePreviewSurface)
                }
                override fun onSurfaceTextureSizeChanged(texture: SurfaceTexture, width: Int, height: Int) = Unit
                override fun onSurfaceTextureDestroyed(texture: SurfaceTexture): Boolean {
                    cameraManager.setSurface(null)
                    wakePreviewSurface?.release()
                    wakePreviewSurface = null
                    return true
                }
                override fun onSurfaceTextureUpdated(texture: SurfaceTexture) = Unit
            }
        }
        home.addView(createCard("Your view") {
            val row = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(FrameLayout(context).apply {
                layoutParams = LinearLayout.LayoutParams(dpToPx(132), dpToPx(176))
                background = GradientDrawable().apply {
                    setColor(ContextCompat.getColor(context, R.color.surface_variant))
                    cornerRadius = dpToPx(14).toFloat()
                }
                clipToOutline = true
                addView(TextView(context).apply {
                    text = "Camera preview"
                    textSize = 12f
                    gravity = Gravity.CENTER
                    setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                    layoutParams = FrameLayout.LayoutParams(
                        FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT
                    )
                })
                addView(wakePreview)
            })
            row.addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(14), 0, 0, 0)
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                transcriptionText.textSize = 16f
                transcriptionText.maxLines = 4
                transcriptionText.setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                addView(transcriptionText)
                transcriptStatus.textSize = 12f
                transcriptStatus.setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                addView(transcriptStatus)
            })
            addView(row)
            commandFeedback.textSize = 13f
            commandFeedback.setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
            addView(commandFeedback)
        })

        agentReplyText = TextView(this).apply {
            text = "Replies will appear here."
            textSize = 16f
            setTextColor(ContextCompat.getColor(context, R.color.text_primary))
        }
        home.addView(createCard("Agent reply") {
            addView(agentReplyText)
            backendSpeechStatus.textSize = 12f
            backendSpeechStatus.setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
            addView(backendSpeechStatus)
        })

        advancedControls = createAdvancedControls(voiceStreamStatus).apply { visibility = View.GONE }
        advancedControls.addView(createMaterialButton("Back to assistant", R.color.button_neutral) {
            showHome()
        })
        home.addView(advancedControls)
        controlRoomStatus = TextView(this).apply {
            text = "Loading Control Room..."
            setTextColor(ContextCompat.getColor(this@MainActivity, R.color.text_secondary))
        }
        controlRoomPage = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dpToPx(16), dpToPx(16), dpToPx(16), 0)
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.background))
            isClickable = true  // do not pass touches through to the home page underneath
            visibility = View.GONE
            addView(controlRoomStatus)
        }
        val pages = FrameLayout(this).apply {
            addView(homeScroll, FrameLayout.LayoutParams(-1, -1))
            addView(controlRoomPage, FrameLayout.LayoutParams(-1, -1))
        }
        sidebar = AppSidebar(this, pages, AppSidebar.Destination.HOME) { destination ->
            when (destination) {
                AppSidebar.Destination.HOME -> showHome()
                AppSidebar.Destination.CONTROL_ROOM -> showControlRoom()
                AppSidebar.Destination.SETTINGS -> showSettings()
            }
        }
        setContentView(sidebar.root)
        handleNavigationIntent(intent)
        updateListeningButton()

        // Observe status updates from manager
        lifecycleScope.launch {
            manager.status.collect { status ->
                statusText.text = status
                statusText.setBackgroundColor(when {
                    status.contains("✅") -> ContextCompat.getColor(this@MainActivity, R.color.success_light)
                    status.contains("⚠️") -> ContextCompat.getColor(this@MainActivity, R.color.warning_light)
                    status.contains("❌") -> ContextCompat.getColor(this@MainActivity, R.color.error_light)
                    else -> ContextCompat.getColor(this@MainActivity, R.color.surface_variant)
                })
            }
        }

        // Observe camera status updates
        lifecycleScope.launch {
            cameraManager.status.collect { status ->
                voiceStreamStatus.text = status
                cameraStatusText.text = "Camera: $status"
                cameraStatusText.setBackgroundColor(when {
                    status.contains("✅") -> ContextCompat.getColor(this@MainActivity, R.color.success_light)
                    status.contains("🎥") -> ContextCompat.getColor(this@MainActivity, R.color.info_light)
                    status.contains("❌") -> ContextCompat.getColor(this@MainActivity, R.color.error_light)
                    else -> ContextCompat.getColor(this@MainActivity, R.color.surface_variant)
                })
            }
        }

        // Observe frame count updates
        lifecycleScope.launch {
            cameraManager.frameCount.collect { count ->
                frameCountText.text = "Frames received: $count"
            }
        }

        // Observe IMU sample count updates
        lifecycleScope.launch {
            cameraManager.imuCount.collect { count ->
                imuCountText.text = "IMU samples: $count"
            }
        }

        checkAndRequestPermissions()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        voiceInvocations.handleIntent(intent)
        handleNavigationIntent(intent)
    }

    private fun handleNavigationIntent(intent: Intent) {
        when (intent.getStringExtra(EXTRA_NAVIGATION)) {
            AppSidebar.Destination.HOME.name -> showHome()
            AppSidebar.Destination.SETTINGS.name -> showSettings()
        }
        intent.removeExtra(EXTRA_NAVIGATION)
    }

    private fun showControlRoom() {
        controlRoomPage.visibility = View.VISIBLE
        sidebar.select(AppSidebar.Destination.CONTROL_ROOM)
        lifecycleScope.launch {
            val host = settingsManager.settingsFlow.first()
                .serverHost.trim().removePrefix("http://").removePrefix("https://")
                .substringBefore('/').substringBefore(':')
            if (host.isBlank()) {
                controlRoomStatus.text = "Set the laptop address in Settings first."
                controlRoomStatus.visibility = View.VISIBLE
                return@launch
            }
            if (controlRoomWeb != null && controlRoomLoadedHost == host && !controlRoomFailed) return@launch
            val web = controlRoomWeb ?: android.webkit.WebView(this@MainActivity).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                webViewClient = object : android.webkit.WebViewClient() {
                    override fun onPageFinished(view: android.webkit.WebView, url: String) {
                        if (!controlRoomFailed) controlRoomStatus.visibility = View.GONE
                    }

                    override fun onReceivedError(
                        view: android.webkit.WebView,
                        request: android.webkit.WebResourceRequest,
                        error: android.webkit.WebResourceError,
                    ) {
                        if (request.isForMainFrame) {
                            controlRoomFailed = true
                            controlRoomStatus.text =
                                "Could not reach Control Room. Check the laptop address and connection."
                            controlRoomStatus.visibility = View.VISIBLE
                        }
                    }
                }
                controlRoomPage.addView(this, LinearLayout.LayoutParams(-1, 0, 1f))
                controlRoomWeb = this
            }
            controlRoomFailed = false
            controlRoomStatus.text = "Loading Control Room..."
            controlRoomStatus.visibility = View.VISIBLE
            controlRoomLoadedHost = host
            web.loadUrl("http://$host:8090/")
        }
    }

    private fun showHome() {
        controlRoomPage.visibility = View.GONE
        advancedControls.visibility = View.GONE
        sidebar.select(AppSidebar.Destination.HOME)
        homeScroll.post { homeScroll.smoothScrollTo(0, 0) }
    }

    private fun showSettings() {
        controlRoomPage.visibility = View.GONE
        advancedControls.visibility = View.VISIBLE
        sidebar.select(AppSidebar.Destination.SETTINGS)
        homeScroll.post { homeScroll.smoothScrollTo(0, advancedControls.top) }
    }

    override fun onBackPressed() {
        if (::sidebar.isInitialized && sidebar.isOpen) sidebar.close()
        else if (controlRoomPage.visibility == View.VISIBLE) {
            if (controlRoomWeb?.canGoBack() == true) controlRoomWeb?.goBack() else showHome()
        }
        else if (advancedControls.visibility == View.VISIBLE) showHome()
        else super.onBackPressed()
    }

    override fun onResume() {
        super.onResume()
        // onStart runs before the lifecycle reaches STARTED on this phone.
        // Resume only after the lifecycle gate in startListeningIfRequested can pass.
        startListeningIfRequested()
    }

    override fun onDestroy() {
        speechManager.stop()
        backendPlaybackTimeouts.values.forEach { backendHandler.removeCallbacks(it) }
        backendPlaybackTimeouts.clear()
        backendWaitingForSco.values.forEach { backendHandler.removeCallbacks(it) }
        backendWaitingForSco.clear()
        backendScoReleaseTask?.let { backendHandler.removeCallbacks(it) }
        backendScoReleaseTask = null
        backendPlayers.values.forEach { it.release() }
        backendPlayers.clear()
        backendEnhancers.values.forEach { it.release() }
        backendEnhancers.clear()
        backendDirectSpeech.clear()
        backendReplyReceivedAt.clear()
        backendProgressRequests.clear()
        backendFirstAudioLogged.clear()
        backendFirstWordLogged.clear()
        if (backendPreviousAudioMode != null) {
            restoreBackendAudioRoute()
        }
        feedbackSpeech?.shutdown()
        feedbackSpeech = null
        unregisterReceiver(backendScoReceiver)
        controlRoomWeb?.destroy()
        controlRoomWeb = null
        cameraManager.shutdown()
        super.onDestroy()
    }

    private fun backendSpeechFile(id: String) = File(cacheDir, "backend-speech-$id.wav")

    private fun playWhenScoReady(id: String) {
        if (id !in backendScoRequests || backendScoConnected) {
            playBackendSpeech(id)
            return
        }
        val fallback = Runnable {
            if (backendWaitingForSco.remove(id) != null) {
                Log.e("BackendSpeech", "Glasses call audio did not connect in time")
                finishBackendSpeech(id, false)
            }
        }
        backendWaitingForSco[id] = fallback
        backendHandler.postDelayed(fallback, 1_500)
    }

    private fun playBackendSpeech(id: String) {
        if (id in backendDirectSpeech) {
            playDirectBackendSpeech(id)
            return
        }
        val audioManager = getSystemService(AudioManager::class.java)
        val outputs = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
        val usePhone = id in backendPhoneRequests
        val useSco = !usePhone && (id in backendScoRequests ||
            audioManager.mode == AudioManager.MODE_IN_COMMUNICATION)
        val output = if (usePhone) {
            outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
        } else if (useSco) {
            outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
        } else {
            outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP }
        }
        if (output == null) {
            finishBackendSpeech(id, false)
            return
        }
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(
                        if (useSco) AudioAttributes.USAGE_VOICE_COMMUNICATION
                        else AudioAttributes.USAGE_MEDIA
                    )
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            player.setDataSource(backendSpeechFile(id).absolutePath)
            if (!player.setPreferredDevice(output)) {
                throw IllegalStateException("Bluetooth output is unavailable")
            }
            player.setOnCompletionListener {
                if (backendPlayers[id] === player) finishBackendSpeech(id, true)
            }
            player.setOnErrorListener { _, _, _ ->
                if (backendPlayers[id] === player) finishBackendSpeech(id, false)
                true
            }
            backendPlayers[id] = player
            player.prepare()
            if (usePhone) {
                try {
                    backendEnhancers[id] = LoudnessEnhancer(player.audioSessionId).apply {
                        setTargetGain(1_500)
                        enabled = true
                    }
                    Log.i("BackendSpeech", "Phone speech gain enabled at 15 dB")
                } catch (error: RuntimeException) {
                    Log.w("BackendSpeech", "Phone speech gain unavailable", error)
                }
            }
            player.start()
            Log.i("BackendSpeech", "Preferred output=${output.type}, routed=${player.routedDevice?.type}")
            backendSpeechStatus.text = if (usePhone) "Playing backend message on phone"
                else "Playing backend message on glasses"
            val timeout = Runnable {
                if (backendPlayers[id] === player) {
                    Log.w("BackendSpeech", "Bluetooth playback timed out")
                    finishBackendSpeech(id, false)
                }
            }
            backendPlaybackTimeouts[id] = timeout
            val durationMs = (backendMessageLengths[id] ?: 0).toLong() * 100
            backendHandler.postDelayed(timeout, durationMs.coerceIn(12_000, 35_000))
        } catch (error: Exception) {
            Log.e("BackendSpeech", "Could not play on Bluetooth output", error)
            backendEnhancers.remove(id)?.release()
            backendPlayers.remove(id)?.release() ?: player.release()
            finishBackendSpeech(id, false)
        }
    }

    private fun playDirectBackendSpeech(id: String) {
        val text = backendDirectSpeech[id] ?: return
        val audioManager = getSystemService(AudioManager::class.java)
        val useSco = id in backendScoRequests
        val outputType = if (useSco) AudioDeviceInfo.TYPE_BLUETOOTH_SCO
            else AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
        if (audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).none { it.type == outputType }) {
            Log.e("BackendSpeech", "Requested glasses output is unavailable: $outputType")
            finishBackendSpeech(id, false)
            return
        }
        val attributes = AudioAttributes.Builder()
            .setUsage(if (useSco) AudioAttributes.USAGE_VOICE_COMMUNICATION else AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        val configured = feedbackSpeech?.setAudioAttributes(attributes)
        val queued = if (configured == TextToSpeech.SUCCESS) {
            feedbackSpeech?.speak(text, TextToSpeech.QUEUE_ADD, null, "backend:$id")
        } else null
        if (queued != TextToSpeech.SUCCESS) {
            Log.e("BackendSpeech", "Could not queue direct TTS: configured=$configured queued=$queued")
            finishBackendSpeech(id, false)
            return
        }
        logBackendSpeechElapsed(id, "Direct speech queued output=$outputType sco=$backendScoConnected")
        backendSpeechStatus.text = "Speaking backend message on glasses"
        val timeout = Runnable {
            if (id in backendDirectSpeech) {
                Log.w("BackendSpeech", "Direct TTS playback timed out")
                feedbackSpeech?.stop()
                finishBackendSpeech(id, false)
            }
        }
        backendPlaybackTimeouts[id] = timeout
        val durationMs = text.length.toLong() * 100
        backendHandler.postDelayed(timeout, durationMs.coerceIn(12_000, 35_000))
    }

    private fun logBackendSpeechElapsed(id: String, milestone: String) {
        val startedAt = backendReplyReceivedAt[id] ?: return
        Log.i("BackendSpeech", "$milestone id=$id elapsed_ms=${SystemClock.elapsedRealtime() - startedAt}")
    }

    /** Stop talking at once because the wearer started speaking. */
    private fun interruptBackendSpeech() {
        Log.i("BackendSpeech", "Interrupted by the wearer")
        val active = backendReplyReceivedAt.keys.toList()
        val inProgress = active.any { it in backendProgressRequests }
        // Clear each request before stopping, so late TTS callbacks are ignored. The laptop is told
        // "played" because the wearer has dealt with the message and the conversation continues.
        active.forEach { finishBackendSpeech(it, true) }
        feedbackSpeech?.stop()
        if (!inProgress) conversationGate.onInterrupted()
        backendSpeechStatus.text = "Listening to you"
    }

    private fun finishBackendSpeech(id: String, played: Boolean) {
        if (id !in backendReplyReceivedAt) return
        logBackendSpeechElapsed(id, if (played) "Playback finished" else "Playback failed")
        backendReplyReceivedAt.remove(id)
        backendDirectSpeech.remove(id)
        backendFirstAudioLogged.remove(id)
        backendFirstWordLogged.remove(id)
        backendWaitingForSco.remove(id)?.let { backendHandler.removeCallbacks(it) }
        backendPlaybackTimeouts.remove(id)?.let { backendHandler.removeCallbacks(it) }
        backendMessageLengths.remove(id)
        backendPhoneRequests.remove(id)
        backendEnhancers.remove(id)?.release()
        backendPlayers.remove(id)?.release()
        backendSpeechFile(id).delete()
        if (backendScoRequests.remove(id) && backendScoRequests.isEmpty()) {
            if (played) {
                val releaseTask = Runnable {
                    if (backendScoRequests.isEmpty()) restoreBackendAudioRoute()
                }
                backendScoReleaseTask = releaseTask
                backendHandler.postDelayed(releaseTask, 5_000)
            } else {
                restoreBackendAudioRoute()
            }
        }
        backendSpeechStatus.text = if (played) "Backend message played" else "Backend speech failed"
        cameraManager.reportSpeakResult(id, if (played) "played" else "failed")
        if (backendProgressRequests.remove(id)) {
            conversationGate.onProgressFinished()
        } else {
            conversationGate.onReplyFinished()
        }
        updateWaitingCue()
    }

    private fun restoreBackendAudioRoute() {
        backendScoReleaseTask?.let { backendHandler.removeCallbacks(it) }
        backendScoReleaseTask = null
        val audioManager = getSystemService(AudioManager::class.java)
        audioManager.isBluetoothScoOn = false
        audioManager.stopBluetoothSco()
        audioManager.mode = backendPreviousAudioMode ?: AudioManager.MODE_NORMAL
        backendPreviousAudioMode = null
        backendScoConnected = false
        backendScoRequests.clear()
    }

    private fun speakFeedback(message: String) {
        if (!feedbackSpeechReady) return
        val audioManager = getSystemService(AudioManager::class.java)
        val bluetoothOutput = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any {
            it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
        }
        if (!bluetoothOutput) return
        feedbackSpeech?.setAudioAttributes(
            AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build()
        )
        feedbackSpeech?.speak(message, TextToSpeech.QUEUE_ADD, null, "command-feedback")
    }

    private fun requestListening() {
        listenRequested = true
        updateListeningButton()
        startListeningIfRequested()
    }

    private fun stopListening() {
        listenRequested = false
        conversationGate.close()
        updateWaitingCue()
        updateListeningButton()
        speechManager.stop()
    }

    private fun updateWaitingCue() {
        waitingCueJob?.cancel()
        waitingCueJob = null
        if (!conversationGate.isWaiting()) return
        waitingCueJob = lifecycleScope.launch {
            delay(1_300)
            while (conversationGate.isWaiting()) {
                transcriptCue.playWaiting()
                delay(2_000)
            }
            if (!conversationGate.isActive()) {
                conversationGate.close()
                backendSpeechStatus.text = "Conversation ended. Say Hey Glasses to begin again."
            }
        }
    }

    private fun updateListeningButton() {
        if (!::listenButton.isInitialized) return
        runOnUiThread {
            listenButton.text = if (listenRequested) "Stop listening" else "Start listening"
            listenButton.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(
                this, if (listenRequested) R.color.button_stop else R.color.primary
            ))
        }
    }

    private fun startListeningIfRequested() {
        if (sdkInitialized && listenRequested && lifecycle.currentState
                .isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)
        ) {
            speechManager.start(cameraManager::startSession)
        }
    }

    private fun createAdvancedControls(voiceStreamStatus: TextView): LinearLayout {
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(createCard("Laptop connection") {
                addView(createTextInputLayout("Laptop address", "192.168.1.32").also {
                    serverHostInput = it.editText as TextInputEditText
                })
                addView(createTextInputLayout("Connection token", "Token from laptop").also {
                    wsTokenInput = it.editText as TextInputEditText
                    wsTokenInput.inputType = InputType.TYPE_CLASS_TEXT or
                        InputType.TYPE_TEXT_VARIATION_PASSWORD
                })
                addView(createMaterialButton("Save connection", R.color.primary) {
                    lifecycleScope.launch {
                        val host = serverHostInput.text.toString().trim()
                        val token = wsTokenInput.text.toString().trim()
                        if (host.isBlank() || token.isBlank()) {
                            Toast.makeText(this@MainActivity, "Enter the laptop address and token", Toast.LENGTH_SHORT).show()
                            return@launch
                        }
                        settingsManager.updateServerConfig(host, token)
                        cameraManager.updateSettings(settingsManager.settingsFlow.first())
                        Toast.makeText(this@MainActivity, "Connection saved", Toast.LENGTH_SHORT).show()
                    }
                })
            })
            lifecycleScope.launch {
                val settings = settingsManager.settingsFlow.first()
                serverHostInput.setText(settings.serverHost)
                wsTokenInput.setText(settings.wsToken)
            }

            addView(createCard("Glasses") {
                addView(createMaterialButton("Pair or reconnect glasses", R.color.primary) {
                    manager.startRegistration(this@MainActivity)
                })
            })
            addView(createCard("Full stream") {
                voiceStreamStatus.textSize = 13f
                voiceStreamStatus.setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                addView(voiceStreamStatus)
                addView(createMaterialButton("Start full stream", R.color.button_start) {
                    cameraManager.startSession()
                    cameraManager.startStreaming()
                })
                addView(createMaterialButton("Stop full stream", R.color.button_neutral) {
                    cameraManager.stopStreaming()
                })
            })
            addView(createCard("Diagnostics") {
                statusText = TextView(context).apply {
                    text = "Initializing glasses..."
                    setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                }
                cameraStatusText = TextView(context).apply {
                    text = "Camera idle"
                    setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                }
                frameCountText = TextView(context).apply { text = "Frames: 0" }
                imuCountText = TextView(context).apply { text = "IMU samples: 0" }
                addView(statusText)
                addView(cameraStatusText)
                addView(frameCountText)
                addView(imuCountText)
            })
        }
    }

    private fun dpToPx(dp: Int): Int {
        return (dp * resources.displayMetrics.density).toInt()
    }

    private fun createCard(title: String, content: LinearLayout.() -> Unit): CardView {
        return CardView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                setMargins(0, 0, 0, dpToPx(16))
            }
            cardElevation = dpToPx(2).toFloat()
            radius = dpToPx(18).toFloat()
            setCardBackgroundColor(ContextCompat.getColor(context, R.color.surface))

            val cardLayout = LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(18), dpToPx(18), dpToPx(18), dpToPx(18))

                // Add title
                addView(TextView(context).apply {
                    text = title
                    textSize = 17f
                    setTypeface(null, android.graphics.Typeface.BOLD)
                    setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                    setPadding(0, 0, 0, dpToPx(12))
                })

                content()
            }

            addView(cardLayout)
        }
    }

    private fun createTextInputLayout(label: String, hint: String): TextInputLayout {
        return TextInputLayout(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                setMargins(0, dpToPx(8), 0, dpToPx(8))
            }
            this.hint = label
            boxBackgroundMode = TextInputLayout.BOX_BACKGROUND_OUTLINE

            val editText = TextInputEditText(this.context).apply {
                this.hint = hint
                textSize = 14f
            }
            addView(editText)
        }
    }

    private fun createMaterialButton(text: String, colorRes: Int, onClick: () -> Unit): MaterialButton {
        return MaterialButton(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                setMargins(0, dpToPx(8), 0, dpToPx(8))
            }
            this.text = text
            textSize = 15f
            isAllCaps = false
            minHeight = dpToPx(52)
            backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(context, colorRes))
            setTextColor(Color.WHITE)
            cornerRadius = dpToPx(14)
            setOnClickListener { onClick() }
        }
    }

    private fun checkAndRequestPermissions() {
        val missing = REQUIRED_PERMISSIONS.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }

        if (missing.isNotEmpty()) {
            statusText.text = "Requesting permissions..."
            ActivityCompat.requestPermissions(this, missing.toTypedArray(), 1001)
        } else {
            initializeSDK()
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1001) {
            initializeSDK()
        }
    }

    private fun initializeSDK() {
        statusText.text = "Initializing SDK..."
        manager.initialize()
        sdkInitialized = true
        voiceInvocations.start()
        startListeningIfRequested()
        android.os.Handler(mainLooper).postDelayed({
            statusText.text = "Glasses services ready"
            statusText.setBackgroundColor(ContextCompat.getColor(this, R.color.success_light))
        }, 500)
    }
}
