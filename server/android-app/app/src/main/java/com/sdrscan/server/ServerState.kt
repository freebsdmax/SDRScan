package com.sdrscan.server

import kotlinx.coroutines.flow.MutableStateFlow

object ServerState {
    val running = MutableStateFlow(false)
    val port = MutableStateFlow(47391)
}
