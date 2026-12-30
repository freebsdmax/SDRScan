// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import kotlinx.coroutines.flow.MutableStateFlow

object SdrState {
    val connected = MutableStateFlow(false)
    val status = MutableStateFlow(Status())
    val profile = MutableStateFlow(Profile())
    val signals = MutableStateFlow<List<Recording>>(emptyList())
    val local = MutableStateFlow<List<LocalRecording>>(emptyList())
    val live = MutableStateFlow(false)
    val manualRecord = MutableStateFlow(false)
    val recordingId = MutableStateFlow<String?>(null)
    val message = MutableStateFlow("")
    val baseUrl = MutableStateFlow("")
    val update = MutableStateFlow<UpdateInfo?>(null)
    val spectrum = MutableStateFlow<SpectrumMsg?>(null)
    val uvd = MutableStateFlow<UvdState?>(null)
    val iqActive = MutableStateFlow(false)
    val iqBusy = MutableStateFlow(false)
    val iqDevices = MutableStateFlow<List<IqRecordDevice>?>(null)
    val iqRecordings = MutableStateFlow<List<IqRecordingInfo>>(emptyList())
}
