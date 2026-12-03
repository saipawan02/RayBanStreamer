package com.glassesstream

import android.content.Intent
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.types.RegistrationState
import com.meta.wearable.dat.core.voiceinvocations.isVoiceInvocationsIntent
import com.meta.wearable.dat.core.voiceinvocations.startVoiceInvocationsStream
import com.meta.wearable.dat.core.voiceinvocations.types.actions.LaunchApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

class VoiceInvocationsManager(
    private val scope: CoroutineScope,
    private val onLaunch: () -> Unit,
) {
    private var collector: Job? = null

    fun handleIntent(intent: Intent) {
        if (isVoiceInvocationsIntent(intent)) onLaunch()
    }

    fun start() {
        if (collector?.isActive == true) return
        collector = scope.launch {
            Wearables.registrationState.first { it == RegistrationState.REGISTERED }
            val stream = Wearables.startVoiceInvocationsStream(AutoDeviceSelector())
            try {
                stream.invocations.collect { invocation ->
                    if (invocation is LaunchApp) {
                        invocation.responseHandle.sendSuccess(null)
                        onLaunch()
                    }
                }
            } finally {
                stream.close()
            }
        }
    }
}
