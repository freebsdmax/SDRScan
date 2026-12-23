// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import kotlinx.coroutines.flow.MutableStateFlow

object ServerState {
    val running = MutableStateFlow(false)
    val starting = MutableStateFlow(false)
    val lastError = MutableStateFlow("")
    val port = MutableStateFlow(47391)
}
