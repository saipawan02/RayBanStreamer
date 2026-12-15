package com.glassesstream

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.SurfaceTexture
import android.graphics.Bitmap
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.audiofx.LoudnessEnhancer
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import android.view.Gravity
import android.view.Surface
import android.view.TextureView
import android.widget.*
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.appcompat.widget.SwitchCompat
import androidx.appcompat.app.AppCompatActivity
import androidx.cardview.widget.CardView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.glassesstream.model.Settings
import com.glassesstream.util.SettingsManager
import com.google.android.material.button.MaterialButton
import com.google.android.material.tabs.TabLayout
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.async
import kotlinx.coroutines.Deferred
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
    private lateinit var statusText: TextView
    private lateinit var cameraStatusText: TextView
    private lateinit var frameCountText: TextView
    private lateinit var imuCountText: TextView
    private lateinit var backendSpeechStatus: TextView
    private val backendHandler = Handler(Looper.getMainLooper())
    private lateinit var manager: WearablesManager
    private lateinit var cameraManager: CameraManager
    private lateinit var settingsManager: SettingsManager
    private lateinit var voiceInvocations: VoiceInvocationsManager
    private lateinit var speechManager: SpeechManager
    private lateinit var transcriptUplink: com.glassesstream.uplink.TranscriptUplink
    private lateinit var transcriptCue: TranscriptFeedbackTone
    private val transcriptPreferences by lazy { getSharedPreferences("voice_transport", MODE_PRIVATE) }
    private var backendSpeechOnPhone = false
    private var transcriptMode = true
    private var sdkInitialized = false
    private var listenRequested = false
    private var wakePhotoJob: Deferred<ByteArray?>? = null
    private lateinit var wakePreview: TextureView
    private var wakePreviewSurface: Surface? = null

    private suspend fun captureWakeFrame(): ByteArray? {
        if (::wakePreview.isInitialized && wakePreview.isAvailable &&
            cameraManager.isCameraStreaming) {
            val bitmap = wakePreview.bitmap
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
    private val backendPhoneRequests = mutableSetOf<String>()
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

        val mainLayout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(ContextCompat.getColor(context, R.color.background))
        }
        val voiceStatus = TextView(this).apply { text = "Voice listening idle" }
        val transcriptionText = TextView(this).apply { text = "No speech heard yet" }
        val commandFeedback = TextView(this).apply { text = "No voice command received yet" }
        val voiceStreamStatus = TextView(this).apply { text = "Media stream idle" }
        backendSpeechStatus = TextView(this).apply { text = "Backend messages offline" }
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
                    Log.i("BackendSpeech", "Synthesis started for $utteranceId")
                }
            }
            override fun onDone(utteranceId: String) {
                if (utteranceId == "warmup") {
                    File(cacheDir, "backend-tts-warmup.wav").delete()
                    Log.i("BackendSpeech", "TTS warmup completed")
                    return
                }
                if (utteranceId.startsWith("backend:")) {
                    Log.i("BackendSpeech", "Synthesis completed")
                    runOnUiThread {
                        val id = utteranceId.removePrefix("backend:")
                        if (id in backendPhoneRequests) playBackendSpeech(id) else playWhenScoReady(id)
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
        cameraManager.onSpeakRequest = { id, text ->
            runOnUiThread {
                val audioManager = getSystemService(AudioManager::class.java)
                val bluetoothOutput = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any {
                    it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                        it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                }
                val playOnPhone = backendSpeechOnPhone
                if (!feedbackSpeechReady || (!playOnPhone && !bluetoothOutput)) {
                    backendSpeechStatus.text = "Backend speech unavailable: output or TTS missing"
                    cameraManager.reportSpeakResult(id, "failed")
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
                            return@runOnUiThread
                        }
                    }
                    backendMessageLengths[id] = text.length
                    val result = feedbackSpeech?.synthesizeToFile(
                        text, Bundle.EMPTY, backendSpeechFile(id), "backend:$id"
                    )
                    backendSpeechStatus.text = "Preparing backend message"
                    if (result != TextToSpeech.SUCCESS) {
                        finishBackendSpeech(id, false)
                    }
                }
            }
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
            onStatus = { voiceStatus.text = it },
            onDelivered = { transcriptCue.play() },
        ).also { it.enabled = true }
        speechManager = SpeechManager(
            lifecycleScope,
            { voiceStatus.text = it },
            { transcript, isFinal ->
                if (transcript.isNotBlank()) {
                    android.util.Log.i("GlassesTranscript", "source=dat final=$isFinal text=$transcript")
                    transcriptionText.text = if (isFinal) "Heard: $transcript" else "Hearing: $transcript"
                    val activated = com.glassesstream.uplink.TranscriptGate.activatedText(transcript)
                    if (!isFinal && activated != null && wakePhotoJob == null) {
                        wakePhotoJob = lifecycleScope.async { captureWakeFrame() }
                    }
                    if (isFinal && activated != null &&
                        !localStreamCommand(commandClassifier.classify(transcript))) {
                        val pendingPhoto = wakePhotoJob
                        wakePhotoJob = null
                        lifecycleScope.launch {
                            val photoJob = pendingPhoto ?: lifecycleScope.async {
                                captureWakeFrame()
                            }
                            val frame = withTimeoutOrNull(4_000) { photoJob.await() }
                            if (!photoJob.isCompleted) photoJob.cancel()
                            Log.i("WakePhoto", "Wake frame bytes=${frame?.size ?: 0}")
                            transcriptUplink.send(
                                settingsManager.settingsFlow.first().serverHost, transcript, frame
                            )
                        }
                    } else if (isFinal) {
                        wakePhotoJob?.cancel()
                        wakePhotoJob = null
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
        val voiceTab = ScrollView(this).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))
                addView(voiceStatus)
            })
        }
        val voiceControls = voiceTab.getChildAt(0) as LinearLayout
        voiceControls.addView(Button(this).apply {
            text = "Listen"
            setOnClickListener {
                lifecycleScope.launch {
                    val permission = Wearables.checkPermissionStatus(Permission.MICROPHONE)
                    if (permission.getOrNull() == PermissionStatus.Granted ||
                        requestWearablesPermission(Permission.MICROPHONE) == PermissionStatus.Granted
                    ) {
                        val cameraPermission = Wearables.checkPermissionStatus(Permission.CAMERA)
                        if (cameraPermission.getOrNull() != PermissionStatus.Granted) {
                            requestWearablesPermission(Permission.CAMERA)
                        }
                        transcriptionText.text = "Waiting for speech..."
                        requestListening()
                    } else {
                        voiceStatus.text = "Glasses microphone access denied"
                    }
                }
            }
        })
        voiceControls.addView(Button(this).apply {
            text = "Test glasses cue"
            setOnClickListener { transcriptCue.play() }
        })
        voiceControls.addView(TextView(this).apply { text = "Live transcription" })
        voiceControls.addView(transcriptionText)
        voiceControls.addView(commandFeedback)
        voiceControls.addView(voiceStreamStatus)
        wakePreview = TextureView(this).apply {
            layoutParams = LinearLayout.LayoutParams(dpToPx(240), dpToPx(426))
            surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                override fun onSurfaceTextureAvailable(texture: SurfaceTexture, width: Int, height: Int) {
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
        voiceControls.addView(wakePreview)
        voiceControls.addView(TextView(this).apply { text = "Agent response audio" })
        val speechOutputGroup = RadioGroup(this).apply {
            orientation = RadioGroup.VERTICAL
        }
        val glassesOption = RadioButton(this).apply {
            id = android.view.View.generateViewId()
            text = "Glasses speaker"
        }
        val phoneOption = RadioButton(this).apply {
            id = android.view.View.generateViewId()
            text = "Phone speaker"
        }
        speechOutputGroup.addView(glassesOption)
        speechOutputGroup.addView(phoneOption)
        speechOutputGroup.check(if (backendSpeechOnPhone) phoneOption.id else glassesOption.id)
        speechOutputGroup.setOnCheckedChangeListener { _, checkedId ->
            backendSpeechOnPhone = checkedId == phoneOption.id
            transcriptPreferences.edit().putBoolean("backend_speech_on_phone", backendSpeechOnPhone).apply()
        }
        voiceControls.addView(speechOutputGroup)
        voiceControls.addView(backendSpeechStatus)
        voiceControls.addView(Button(this).apply {
            text = "Stop listening and streaming"
            setOnClickListener {
                stopListening()
                cameraManager.stopSession()
                voiceStatus.text = "Voice listening idle"
            }
        })

        // Create TabLayout
        val tabLayout = TabLayout(this).apply {
            setBackgroundColor(ContextCompat.getColor(context, R.color.primary))
            setTabTextColors(
                ContextCompat.getColor(context, R.color.primary_light),
                Color.WHITE
            )
            tabMode = TabLayout.MODE_SCROLLABLE
            addTab(newTab().setText("Settings").setIcon(android.R.drawable.ic_menu_manage))
            addTab(newTab().setText("Devices").setIcon(android.R.drawable.ic_menu_info_details))
            addTab(newTab().setText("Stream").setIcon(android.R.drawable.ic_menu_camera))
            addTab(newTab().setText("Status").setIcon(android.R.drawable.ic_menu_view))
            addTab(newTab().setText("Voice").setIcon(android.R.drawable.ic_btn_speak_now))
            mainLayout.addView(this)
        }

        // Create content container for tabs
        val tabContentContainer = FrameLayout(this).apply {
            id = android.R.id.content
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT
            )
            mainLayout.addView(this)
        }

        // Create tab contents
        val settingsTab = createSettingsTab()
        val devicesTab = createDevicesTab()
        val streamTab = createStreamTab()
        val statusTab = createStatusTab()

        // Show settings tab by default
        tabContentContainer.removeAllViews()
        tabContentContainer.addView(settingsTab)

        // Handle tab selection
        tabLayout.addOnTabSelectedListener(object : TabLayout.OnTabSelectedListener {
            override fun onTabSelected(tab: TabLayout.Tab) {
                tabContentContainer.removeAllViews()
                when (tab.position) {
                    0 -> tabContentContainer.addView(settingsTab)
                    1 -> tabContentContainer.addView(devicesTab)
                    2 -> tabContentContainer.addView(streamTab)
                    3 -> tabContentContainer.addView(statusTab)
                    4 -> tabContentContainer.addView(voiceTab)
                }
            }
            override fun onTabUnselected(tab: TabLayout.Tab) {}
            override fun onTabReselected(tab: TabLayout.Tab) {}
        })

        setContentView(mainLayout)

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
    }

    override fun onStart() {
        super.onStart()
        startListeningIfRequested()
    }

    override fun onStop() {
        speechManager.stop()
        super.onStop()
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
        if (backendPreviousAudioMode != null) {
            restoreBackendAudioRoute()
        }
        feedbackSpeech?.shutdown()
        feedbackSpeech = null
        unregisterReceiver(backendScoReceiver)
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
            if (backendWaitingForSco.remove(id) != null) playBackendSpeech(id)
        }
        backendWaitingForSco[id] = fallback
        backendHandler.postDelayed(fallback, 1_500)
    }

    private fun playBackendSpeech(id: String) {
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

    private fun finishBackendSpeech(id: String, played: Boolean) {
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
        startListeningIfRequested()
    }

    private fun stopListening() {
        listenRequested = false
        speechManager.stop()
    }

    private fun startListeningIfRequested() {
        if (sdkInitialized && listenRequested && lifecycle.currentState
                .isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)
        ) {
            speechManager.start(cameraManager::startSession)
        }
    }

    private fun createSettingsTab(): ScrollView {
        return ScrollView(this).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))

                addView(createCard("Server Configuration") {
                    addView(TextView(context).apply {
                        text = "Configure the server connection details"
                        textSize = 14f
                        setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                        setPadding(0, 0, 0, dpToPx(16))
                    })

                    addView(createTextInputLayout("Server Host", "192.168.1.100").also {
                        serverHostInput = it.editText as TextInputEditText
                    })
                    addView(createTextInputLayout("WebSocket Token", "your-token-here").also {
                        wsTokenInput = it.editText as TextInputEditText
                    })
                    addView(createMaterialButton("Save Settings", R.color.primary) {
                        lifecycleScope.launch {
                            val host = serverHostInput.text.toString()
                            val token = wsTokenInput.text.toString()
                            android.util.Log.i("MainActivity", "Saving settings: host=$host, token=${if(token.isNotEmpty()) "***" else "empty"}")
                            settingsManager.updateServerConfig(host, token)
                            val newSettings = settingsManager.settingsFlow.first()
                            cameraManager.updateSettings(newSettings)
                            android.util.Log.i("MainActivity", "Settings applied to CameraManager")
                            Toast.makeText(this@MainActivity, "Settings saved successfully!", Toast.LENGTH_SHORT).show()
                        }
                    })
                })

                lifecycleScope.launch {
                    settingsManager.settingsFlow.collect { settings ->
                        serverHostInput.setText(settings.serverHost)
                        wsTokenInput.setText(settings.wsToken)
                    }
                }
            })
        }
    }

    private fun createDevicesTab(): ScrollView {
        return ScrollView(this).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))

                addView(createCard("Ray-Ban Meta Glasses") {
                    addView(TextView(context).apply {
                        text = "Manage your Ray-Ban Meta glasses connection"
                        textSize = 14f
                        setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                        setPadding(0, 0, 0, dpToPx(16))
                    })

                    addView(createMaterialButton("Register with Glasses", R.color.primary) {
                        manager.startRegistration(this@MainActivity)
                        Toast.makeText(this@MainActivity, "Opening Meta AI app...", Toast.LENGTH_SHORT).show()
                    })
                    addView(createMaterialButton("Check Devices", R.color.button_neutral) {
                        val info = manager.getDeviceList()
                        statusText.text = info
                        statusText.setBackgroundColor(ContextCompat.getColor(context, R.color.warning_light))
                    })
                    addView(createMaterialButton("Request Camera Access", R.color.accent) {
                        lifecycleScope.launch {
                            statusText.text = "Requesting camera permission..."
                            statusText.setBackgroundColor(ContextCompat.getColor(context, R.color.surface_variant))
                            val status = requestWearablesPermission(Permission.CAMERA)
                            statusText.text = "Camera permission: $status"
                            statusText.setBackgroundColor(
                                if (status == PermissionStatus.Granted)
                                    ContextCompat.getColor(context, R.color.success_light)
                                else
                                    ContextCompat.getColor(context, R.color.error_light)
                            )
                        }
                    })
                    addView(createMaterialButton("Request Microphone Access", R.color.accent) {
                        lifecycleScope.launch {
                            statusText.text = "Requesting microphone permission..."
                            statusText.setBackgroundColor(ContextCompat.getColor(context, R.color.surface_variant))
                            val status = requestWearablesPermission(Permission.MICROPHONE)
                            statusText.text = "Microphone permission: $status"
                            statusText.setBackgroundColor(
                                if (status == PermissionStatus.Granted)
                                    ContextCompat.getColor(context, R.color.success_light)
                                else
                                    ContextCompat.getColor(context, R.color.error_light)
                            )
                        }
                    })
                    addView(createMaterialButton("Update Firmware", R.color.info) {
                        val success = manager.openFirmwareUpdate(this@MainActivity)
                        if (success) {
                            Toast.makeText(this@MainActivity, "Opening firmware update...", Toast.LENGTH_SHORT).show()
                        } else {
                            Toast.makeText(this@MainActivity, "No update available", Toast.LENGTH_SHORT).show()
                        }
                    })
                })
            })
        }
    }

    private fun createStreamTab(): ScrollView {
        return ScrollView(this).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))

                addView(createCard("Live Preview") {
                    val surfaceView = SurfaceView(this@MainActivity).apply {
                        layoutParams = LinearLayout.LayoutParams(
                            dpToPx(252),
                            dpToPx(448)
                        ).apply {
                            gravity = Gravity.CENTER_HORIZONTAL
                            setMargins(0, dpToPx(8), 0, dpToPx(8))
                        }
                        setZOrderOnTop(true)

                        holder.addCallback(object : SurfaceHolder.Callback {
                            override fun surfaceCreated(holder: SurfaceHolder) {
                                holder.setFixedSize(504, 896)
                                cameraManager.setSurface(holder.surface)
                            }
                            override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}
                            override fun surfaceDestroyed(holder: SurfaceHolder) {
                                cameraManager.setSurface(null)
                            }
                        })
                    }
                    addView(surfaceView)
                })

                addView(createCard("Camera Status") {
                    cameraStatusText = TextView(this@MainActivity).apply {
                        text = "Camera: Ready"
                        textSize = 16f
                        setPadding(dpToPx(16), dpToPx(12), dpToPx(16), dpToPx(12))
                        setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                        setBackgroundColor(ContextCompat.getColor(context, R.color.surface_variant))
                    }
                    addView(cameraStatusText)
                })

                addView(createCard("Server Upload Configuration") {
                    addView(TextView(context).apply {
                        text = "Control what data is sent to server\n(All streams active on phone)"
                        textSize = 13f
                        setTextColor(ContextCompat.getColor(context, R.color.text_secondary))
                        setPadding(0, 0, 0, dpToPx(12))
                    })

                    // Video Toggle
                    val videoSwitch = SwitchCompat(context).apply {
                        text = "📹 Upload Video to Server"
                        textSize = 16f
                        isChecked = true
                        setPadding(dpToPx(16), dpToPx(8), dpToPx(16), dpToPx(8))
                        setOnCheckedChangeListener { _, isChecked ->
                            cameraManager.setVideoUploadEnabled(isChecked)
                            if (isChecked) {
                                Toast.makeText(context, "Video upload ON", Toast.LENGTH_SHORT).show()
                            } else {
                                Toast.makeText(context, "Video upload OFF (saves bandwidth)", Toast.LENGTH_SHORT).show()
                            }
                        }
                    }
                    addView(videoSwitch)

                    addView(TextView(context).apply {
                        text = "Stream commands stay on phone. Other Hey Glasses requests go to laptop as transcripts until voice upload starts."
                    })

                    // IMU Toggle
                    val imuSwitch = SwitchCompat(context).apply {
                        text = "📊 Upload IMU to Server"
                        textSize = 16f
                        isChecked = true
                        setPadding(dpToPx(16), dpToPx(8), dpToPx(16), dpToPx(8))
                        setOnCheckedChangeListener { _, isChecked ->
                            cameraManager.setImuUploadEnabled(isChecked)
                            if (isChecked) {
                                Toast.makeText(context, "IMU upload ON", Toast.LENGTH_SHORT).show()
                            } else {
                                Toast.makeText(context, "IMU upload OFF", Toast.LENGTH_SHORT).show()
                            }
                        }
                    }
                    addView(imuSwitch)
                })

                addView(createCard("Streaming Controls") {
                    addView(createMaterialButton("Start Session", R.color.primary) {
                        cameraManager.startSession()
                    })

                    addView(createMaterialButton("▶ Start Streaming", R.color.button_start) {
                        cameraManager.startStreaming()
                    })

                    addView(createMaterialButton("⏹ Stop Streaming", R.color.button_stop) {
                        cameraManager.stopStreaming()
                    })
                })
            })
        }
    }

    private fun createStatusTab(): ScrollView {
        return ScrollView(this).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))

                addView(createCard("System Status") {
                    statusText = TextView(this@MainActivity).apply {
                        text = "Initializing..."
                        textSize = 16f
                        setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))
                        setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                        setBackgroundColor(ContextCompat.getColor(context, R.color.surface_variant))
                        minHeight = dpToPx(120)
                    }
                    addView(statusText)
                })

                addView(createCard("Statistics") {
                    frameCountText = TextView(this@MainActivity).apply {
                        text = "Frames: 0"
                        textSize = 16f
                        setPadding(dpToPx(16), dpToPx(12), dpToPx(16), dpToPx(12))
                        setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                    }
                    addView(frameCountText)

                    imuCountText = TextView(this@MainActivity).apply {
                        text = "IMU samples: 0"
                        textSize = 16f
                        setPadding(dpToPx(16), dpToPx(12), dpToPx(16), dpToPx(12))
                        setTextColor(ContextCompat.getColor(context, R.color.text_primary))
                    }
                    addView(imuCountText)
                })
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
            cardElevation = dpToPx(4).toFloat()
            radius = dpToPx(8).toFloat()
            setCardBackgroundColor(ContextCompat.getColor(context, R.color.surface))

            val cardLayout = LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dpToPx(16), dpToPx(16), dpToPx(16), dpToPx(16))

                // Add title
                addView(TextView(context).apply {
                    text = title
                    textSize = 18f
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
            textSize = 14f
            setBackgroundColor(ContextCompat.getColor(context, colorRes))
            setTextColor(Color.WHITE)
            cornerRadius = dpToPx(8)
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
            statusText.text = "✅ SDK Ready!\n\nTap CHECK DEVICES button to test."
            statusText.setBackgroundColor(ContextCompat.getColor(this, R.color.success_light))
        }, 500)
    }
}
