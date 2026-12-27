// SPDX-License-Identifier: GPL-3.0-or-later
using System.IO;
using System.Net.Http;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;

namespace SdrScan.Wpf;

public sealed class SdrClient : IAsyncDisposable
{
    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(30) };

    private readonly SemaphoreSlim _sendLock = new(1, 1);
    private readonly object _sessionSync = new();
    private volatile ClientWebSocket? _ws;
    private CancellationTokenSource? _cts;
    private TaskCompletionSource<HelloMsg>? _hello;
    private int _generation;
    private string _pendingRecId = "";
    private string _baseUrl = "";

    public HelloMsg? Hello { get; private set; }
    public string BaseUrl => _baseUrl;
    public bool Connected
    {
        get
        {
            var ws = _ws;
            if (ws == null) return false;
            try { return ws.State == WebSocketState.Open; }
            catch { return false; }
        }
    }

    public event Action<StateMsg>? StateChanged;
    public event Action<ScanProfile>? ProfileChanged;
    public event Action<RecordingInfo>? SignalStarted;
    public event Action<RecordingInfo>? SignalEnded;
    public event Action<string>? SignalDiscarded;
    public event Action<AudioMeta, byte[]>? AudioReceived;
    public event Action<SpectrumMsg>? SpectrumReceived;
    public event Action<UvdState>? UvdReceived;
    public event Action<RecordFilter, Dictionary<string, RecordFilter>, Dictionary<string, RecordFilter>>? RecordFilterUpdated;
    public event Action<string>? ErrorMessage;
    public event Action<bool>? ConnectionChanged;

    private bool IsCurrent(ClientWebSocket ws, int generation)
    {
        lock (_sessionSync)
            return generation == _generation && ReferenceEquals(_ws, ws);
    }

    private bool DetachSession(
        ClientWebSocket ws,
        CancellationTokenSource cts,
        TaskCompletionSource<HelloMsg> hello,
        int generation)
    {
        bool owned;
        lock (_sessionSync)
        {
            owned = generation == _generation && ReferenceEquals(_ws, ws);
            if (owned)
            {
                _ws = null;
                _cts = null;
                _hello = null;
                _generation++;
            }
        }
        hello.TrySetException(new InvalidOperationException("connection closed"));
        if (!owned) return false;
        cts.Cancel();
        try { ws.Abort(); } catch { }
        try { ws.Dispose(); } catch { }
        cts.Dispose();
        return true;
    }

    public async Task ConnectAsync(string baseUrl, CancellationToken ct = default)
    {
        await DisconnectCoreAsync(notify: false);

        _baseUrl = baseUrl.Trim().TrimEnd('/');
        if (!_baseUrl.StartsWith("http", StringComparison.OrdinalIgnoreCase))
            _baseUrl = "http://" + _baseUrl;

        var cts = new CancellationTokenSource();
        var ws = new ClientWebSocket();
        // Detect a dead network/server even when no frames are arriving.
        ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(10);
        var hello = new TaskCompletionSource<HelloMsg>(TaskCreationOptions.RunContinuationsAsynchronously);
        int generation;
        lock (_sessionSync)
        {
            generation = ++_generation;
            _ws = ws;
            _cts = cts;
            _hello = hello;
        }
        Hello = null;

        var wsUri = new Uri(
            _baseUrl.Replace("https://", "wss://").Replace("http://", "ws://") + "/ws");
        try
        {
            await ws.ConnectAsync(wsUri, ct).ConfigureAwait(false);
            _ = Task.Run(() => ReceiveLoopAsync(ws, cts, generation, hello));
            await hello.Task.WaitAsync(TimeSpan.FromSeconds(10), ct).ConfigureAwait(false);
            if (!IsCurrent(ws, generation))
                throw new OperationCanceledException("connection superseded");
            ConnectionChanged?.Invoke(true);
        }
        catch
        {
            DetachSession(ws, cts, hello, generation);
            throw;
        }
    }

    private async Task ReceiveLoopAsync(
        ClientWebSocket ws,
        CancellationTokenSource cts,
        int generation,
        TaskCompletionSource<HelloMsg> hello)
    {
        var ct = cts.Token;
        var buffer = new byte[64 * 1024];
        using var message = new MemoryStream();

        try
        {
            while (!ct.IsCancellationRequested && ws.State == WebSocketState.Open)
            {
                var result = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct);
                if (result.MessageType == WebSocketMessageType.Close) break;

                message.Write(buffer, 0, result.Count);
                if (!result.EndOfMessage) continue;

                var payload = message.ToArray();
                message.SetLength(0);
                if (!IsCurrent(ws, generation)) break;

                if (result.MessageType == WebSocketMessageType.Text)
                    HandleText(Encoding.UTF8.GetString(payload), hello);
                else
                    AudioReceived?.Invoke(new AudioMeta { RecId = _pendingRecId }, payload);
            }
        }
        catch (OperationCanceledException) { }
        catch (WebSocketException) { }
        catch (Exception ex)
        {
            ErrorMessage?.Invoke("WebSocket: " + ex.Message);
        }
        finally
        {
            var owned = DetachSession(ws, cts, hello, generation);
            if (owned) ConnectionChanged?.Invoke(false);
        }
    }

    private void HandleText(string text, TaskCompletionSource<HelloMsg> hello)
    {
        try
        {
            using var doc = JsonDocument.Parse(text);
            if (!doc.RootElement.TryGetProperty("type", out var typeElement)) return;

            switch (typeElement.GetString())
            {
                case "hello":
                    Hello = doc.RootElement.Deserialize<HelloMsg>(Json.Options);
                    if (Hello != null)
                    {
                        ProfileChanged?.Invoke(Hello.Profile);
                        StateChanged?.Invoke(Hello.State);
                        RecordFilterUpdated?.Invoke(
                            Hello.RecordFilter ?? new RecordFilter(),
                            Hello.RecordFilterBuiltins ?? new Dictionary<string, RecordFilter>(),
                            Hello.RecordFilterPresets ?? new Dictionary<string, RecordFilter>());
                        hello.TrySetResult(Hello);
                    }
                    break;

                case "record_filter":
                    {
                        var filter = doc.RootElement.TryGetProperty("filter", out var filterEl)
                            ? filterEl.Deserialize<RecordFilter>(Json.Options)
                            : null;
                        var builtins = doc.RootElement.TryGetProperty("builtins", out var builtinsEl)
                            ? builtinsEl.Deserialize<Dictionary<string, RecordFilter>>(Json.Options)
                            : null;
                        var presets = doc.RootElement.TryGetProperty("presets", out var presetsEl)
                            ? presetsEl.Deserialize<Dictionary<string, RecordFilter>>(Json.Options)
                            : null;
                        if (filter != null)
                        {
                            RecordFilterUpdated?.Invoke(
                                filter,
                                builtins ?? new Dictionary<string, RecordFilter>(),
                                presets ?? new Dictionary<string, RecordFilter>());
                        }
                    }
                    break;

                case "state":
                    var state = doc.RootElement.Deserialize<StateMsg>(Json.Options);
                    if (state != null) StateChanged?.Invoke(state);
                    break;

                case "profile":
                    var profile = doc.RootElement.GetProperty("profile").Deserialize<ScanProfile>(Json.Options);
                    if (profile != null) ProfileChanged?.Invoke(profile);
                    break;

                case "signal_start":
                    var started = doc.RootElement.GetProperty("recording").Deserialize<RecordingInfo>(Json.Options);
                    if (started != null) SignalStarted?.Invoke(started);
                    break;

                case "signal_end":
                    var ended = doc.RootElement.GetProperty("recording").Deserialize<RecordingInfo>(Json.Options);
                    if (ended != null) SignalEnded?.Invoke(ended);
                    break;

                case "signal_discard":
                    SignalDiscarded?.Invoke(doc.RootElement.GetProperty("rec_id").GetString() ?? "");
                    break;

                case "audio":
                    _pendingRecId = doc.RootElement.GetProperty("rec_id").GetString() ?? "";
                    break;

                case "spectrum":
                    var spectrum = doc.RootElement.Deserialize<SpectrumMsg>(Json.Options);
                    if (spectrum != null) SpectrumReceived?.Invoke(spectrum);
                    break;

                case "uvd":
                    var uvd = doc.RootElement.GetProperty("uvd").Deserialize<UvdState>(Json.Options);
                    if (uvd != null) UvdReceived?.Invoke(uvd);
                    break;

                case "error":
                case "warn":
                    var message = doc.RootElement.TryGetProperty("message", out var value)
                        ? value.GetString()
                        : null;
                    ErrorMessage?.Invoke(message ?? typeElement.GetString() ?? "error");
                    break;
            }
        }
        catch (Exception ex)
        {
            ErrorMessage?.Invoke("parse: " + ex.Message);
        }
    }

    public async Task SendAsync(object payload, CancellationToken ct = default)
    {
        var ws = _ws ?? throw new InvalidOperationException("not connected");
        var bytes = JsonSerializer.SerializeToUtf8Bytes(payload, Json.Options);

        await _sendLock.WaitAsync(ct);
        try
        {
            await ws.SendAsync(bytes, WebSocketMessageType.Text, true, ct);
        }
        finally
        {
            _sendLock.Release();
        }
    }

    public async Task<SystemSnapshot?> GetSystemAsync(CancellationToken ct = default)
    {
        var baseUrl = _baseUrl;
        if (string.IsNullOrEmpty(baseUrl) || !Connected) return null;
        return await Http.GetFromJsonAsync<SystemSnapshot>($"{baseUrl}/api/system", Json.Options, ct);
    }

    public async Task<List<RecordingInfo>> GetRecordingsAsync(long sinceMs, CancellationToken ct = default)
    {
        var url = $"{_baseUrl}/api/recordings?since_ms={sinceMs}&limit=500";
        var items = await Http.GetFromJsonAsync<List<RecordingInfo>>(url, Json.Options, ct);
        return items ?? new List<RecordingInfo>();
    }

    public async Task<byte[]> DownloadAsync(string id, CancellationToken ct = default)
    {
        return await Http.GetByteArrayAsync($"{_baseUrl}/api/recordings/{id}/audio", ct);
    }

    public async Task DeleteRecordingAsync(string id, CancellationToken ct = default)
    {
        using var response = await Http.DeleteAsync($"{_baseUrl}/api/recordings/{id}", ct);
        response.EnsureSuccessStatusCode();
    }

    /* ------------------------------------------------------------------ */
    /* remote server update (REST, works even while the WebSocket is down) */
    /* ------------------------------------------------------------------ */

    private string RequireBaseUrl()
    {
        var baseUrl = _baseUrl;
        if (string.IsNullOrEmpty(baseUrl))
            throw new ServerUpdateException("Немає підключення до сервера");
        return baseUrl;
    }

    private static async Task<string> ReadErrorDetailAsync(HttpResponseMessage response, CancellationToken ct)
    {
        try
        {
            var text = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            if (string.IsNullOrWhiteSpace(text)) return "";
            try
            {
                using var doc = JsonDocument.Parse(text);
                if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                    doc.RootElement.TryGetProperty("detail", out var detail))
                {
                    if (detail.ValueKind == JsonValueKind.String) return detail.GetString() ?? "";
                    return detail.ToString();
                }
            }
            catch (JsonException) { }
            return text.Trim();
        }
        catch
        {
            return "";
        }
    }

    private static async Task EnsureUpdateSuccessAsync(HttpResponseMessage response, CancellationToken ct)
    {
        if (response.IsSuccessStatusCode) return;
        var code = (int)response.StatusCode;
        var detail = await ReadErrorDetailAsync(response, ct).ConfigureAwait(false);
        if (response.StatusCode == System.Net.HttpStatusCode.NotFound)
        {
            throw new ServerUpdateException(
                "Сервер не підтримує віддалене оновлення (потрібна новіша версія сервера)", code);
        }
        throw new ServerUpdateException(
            string.IsNullOrWhiteSpace(detail) ? $"Сервер відповів HTTP {code}" : detail, code);
    }

    /// <summary>GET /api/update/check — server version, capability and both channels.</summary>
    public async Task<ServerUpdateCheck> GetUpdateCheckAsync(CancellationToken ct = default)
    {
        var baseUrl = RequireBaseUrl();
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(20));
        try
        {
            using var response = await Http
                .GetAsync($"{baseUrl}/api/update/check", timeout.Token)
                .ConfigureAwait(false);
            await EnsureUpdateSuccessAsync(response, timeout.Token).ConfigureAwait(false);
            var info = await response.Content
                .ReadFromJsonAsync<ServerUpdateCheck>(Json.Options, timeout.Token)
                .ConfigureAwait(false);
            return info ?? throw new ServerUpdateException("Сервер повернув некоректну відповідь");
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new ServerUpdateException("Сервер не відповів вчасно");
        }
        catch (HttpRequestException ex)
        {
            throw new ServerUpdateException("Немає зв'язку із сервером: " + ex.Message);
        }
        catch (JsonException)
        {
            throw new ServerUpdateException("Сервер повернув некоректну відповідь");
        }
    }

    /// <summary>POST /api/update/start — starts the background update on the server.</summary>
    public async Task<ServerUpdateStatus> StartServerUpdateAsync(
        string channel, string? version = null, CancellationToken ct = default)
    {
        var baseUrl = RequireBaseUrl();
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(15));
        try
        {
            var payload = new Dictionary<string, object?> { ["channel"] = channel };
            if (!string.IsNullOrWhiteSpace(version)) payload["version"] = version;
            using var content = new StringContent(
                JsonSerializer.Serialize(payload, Json.Options), Encoding.UTF8, "application/json");
            using var response = await Http
                .PostAsync($"{baseUrl}/api/update/start", content, timeout.Token)
                .ConfigureAwait(false);
            await EnsureUpdateSuccessAsync(response, timeout.Token).ConfigureAwait(false);
            var status = await response.Content
                .ReadFromJsonAsync<ServerUpdateStatus>(Json.Options, timeout.Token)
                .ConfigureAwait(false);
            return status ?? new ServerUpdateStatus { State = "checking" };
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new ServerUpdateException("Сервер не відповів вчасно");
        }
        catch (HttpRequestException ex)
        {
            throw new ServerUpdateException("Немає зв'язку із сервером: " + ex.Message);
        }
        catch (JsonException)
        {
            throw new ServerUpdateException("Сервер повернув некоректну відповідь");
        }
    }

    /// <summary>GET /api/update/status — progress of the server self-update.</summary>
    public async Task<ServerUpdateStatus> GetUpdateStatusAsync(CancellationToken ct = default)
    {
        var baseUrl = RequireBaseUrl();
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(4));
        try
        {
            using var response = await Http
                .GetAsync($"{baseUrl}/api/update/status", timeout.Token)
                .ConfigureAwait(false);
            await EnsureUpdateSuccessAsync(response, timeout.Token).ConfigureAwait(false);
            var status = await response.Content
                .ReadFromJsonAsync<ServerUpdateStatus>(Json.Options, timeout.Token)
                .ConfigureAwait(false);
            return status ?? new ServerUpdateStatus();
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new ServerUpdateException("Сервер не відповів вчасно");
        }
        catch (HttpRequestException ex)
        {
            throw new ServerUpdateException("Немає зв'язку із сервером: " + ex.Message);
        }
        catch (JsonException)
        {
            throw new ServerUpdateException("Сервер повернув некоректну відповідь");
        }
    }

    /// <summary>GET /api/health — returns null while the server is unreachable/restarting.</summary>
    public async Task<ServerHealth?> GetHealthAsync(CancellationToken ct = default)
    {
        var baseUrl = _baseUrl;
        if (string.IsNullOrEmpty(baseUrl)) return null;
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(3));
        try
        {
            using var response = await Http
                .GetAsync($"{baseUrl}/api/health", timeout.Token)
                .ConfigureAwait(false);
            if (!response.IsSuccessStatusCode) return null;
            return await response.Content
                .ReadFromJsonAsync<ServerHealth>(Json.Options, timeout.Token)
                .ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch
        {
            return null;
        }
    }

    public Task DisconnectAsync() => DisconnectCoreAsync(notify: true);

    private async Task DisconnectCoreAsync(bool notify)
    {
        ClientWebSocket? ws;
        CancellationTokenSource? cts;
        TaskCompletionSource<HelloMsg>? hello;
        bool wasOpen;
        lock (_sessionSync)
        {
            ws = _ws;
            cts = _cts;
            hello = _hello;
            _ws = null;
            _cts = null;
            _hello = null;
            _generation++;
            wasOpen = false;
            if (ws != null)
            {
                try { wasOpen = ws.State == WebSocketState.Open; }
                catch { }
            }
        }

        cts?.Cancel();
        if (ws != null)
        {
            try
            {
                if (wasOpen)
                {
                    // Never block reconnection on a dead network: close
                    // handshake is bounded to half a second, then abort.
                    using var closeCts = new CancellationTokenSource(TimeSpan.FromMilliseconds(500));
                    await ws.CloseAsync(
                        WebSocketCloseStatus.NormalClosure, "bye", closeCts.Token
                    ).ConfigureAwait(false);
                }
            }
            catch { /* already gone */ }
            try { ws.Abort(); } catch { }
            try { ws.Dispose(); } catch { }
        }
        cts?.Dispose();
        hello?.TrySetException(new InvalidOperationException("disconnected"));
        if (notify && wasOpen) ConnectionChanged?.Invoke(false);
    }

    public async ValueTask DisposeAsync()
    {
        await DisconnectAsync();
        _sendLock.Dispose();
    }
}

/// <summary>A user-presentable server update API failure.</summary>
public sealed class ServerUpdateException : Exception
{
    public int StatusCode { get; }

    public ServerUpdateException(string message, int statusCode = 0) : base(message)
    {
        StatusCode = statusCode;
    }
}

/// <summary>One channel entry from GET /api/update/check.</summary>
public sealed class ServerUpdateChannel
{
    public string Channel { get; set; } = "";
    public bool Available { get; set; }
    public string? Version { get; set; }
    public bool Reinstall { get; set; }
    public string Tag { get; set; } = "";
    public bool Prerelease { get; set; }
    public string Page { get; set; } = "";
    public string PublishedAt { get; set; } = "";
    public string Notes { get; set; } = "";
    public string AssetName { get; set; } = "";
    public string Download { get; set; } = "";
    public long AssetSize { get; set; }
    public string ChecksumUrl { get; set; } = "";
    public string Reason { get; set; } = "";
}

/// <summary>Response of GET /api/update/check.</summary>
public sealed class ServerUpdateCheck
{
    public string Current { get; set; } = "";
    public string Platform { get; set; } = "";
    public string Asset { get; set; } = "";
    public bool CanUpdate { get; set; }
    public string Mode { get; set; } = "";
    public string Reason { get; set; } = "";
    public Dictionary<string, ServerUpdateChannel> Channels { get; set; } = new();
}

/// <summary>Response of GET /api/update/status and POST /api/update/start.</summary>
public sealed class ServerUpdateStatus
{
    public string State { get; set; } = "idle";
    public double Progress { get; set; }
    public string? Version { get; set; }
    public string Message { get; set; } = "";
    public string Error { get; set; } = "";
}

/// <summary>Response of GET /api/health.</summary>
public sealed class ServerHealth
{
    public bool Ok { get; set; }
    public string Version { get; set; } = "";
}
