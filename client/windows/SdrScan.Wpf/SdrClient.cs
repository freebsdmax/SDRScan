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
    private ClientWebSocket? _ws;
    private CancellationTokenSource? _cts;
    private TaskCompletionSource<HelloMsg>? _hello;
    private string _pendingRecId = "";
    private string _baseUrl = "";

    public HelloMsg? Hello { get; private set; }
    public string BaseUrl => _baseUrl;
    public bool Connected => _ws?.State == WebSocketState.Open;

    public event Action<StateMsg>? StateChanged;
    public event Action<ScanProfile>? ProfileChanged;
    public event Action<RecordingInfo>? SignalStarted;
    public event Action<RecordingInfo>? SignalEnded;
    public event Action<string>? SignalDiscarded;
    public event Action<AudioMeta, byte[]>? AudioReceived;
    public event Action<SpectrumMsg>? SpectrumReceived;
    public event Action<UvdState>? UvdReceived;
    public event Action<string>? ErrorMessage;
    public event Action<bool>? ConnectionChanged;

    public async Task ConnectAsync(string baseUrl, CancellationToken ct = default)
    {
        await DisconnectAsync();

        _baseUrl = baseUrl.Trim().TrimEnd('/');
        if (!_baseUrl.StartsWith("http", StringComparison.OrdinalIgnoreCase))
            _baseUrl = "http://" + _baseUrl;

        _cts = new CancellationTokenSource();
        _ws = new ClientWebSocket();
        // Detect a dead network/server even when no frames are arriving.
        _ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(10);
        _hello = new TaskCompletionSource<HelloMsg>(TaskCreationOptions.RunContinuationsAsynchronously);

        var wsUri = new Uri(
            _baseUrl.Replace("https://", "wss://").Replace("http://", "ws://") + "/ws");

        await _ws.ConnectAsync(wsUri, ct);
        ConnectionChanged?.Invoke(true);
        _ = Task.Run(() => ReceiveLoopAsync(_cts.Token));
        await _hello.Task.WaitAsync(TimeSpan.FromSeconds(10), ct);
    }

    private async Task ReceiveLoopAsync(CancellationToken ct)
    {
        var buffer = new byte[64 * 1024];
        using var message = new MemoryStream();

        try
        {
            while (!ct.IsCancellationRequested && _ws is { State: WebSocketState.Open })
            {
                var result = await _ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct);
                if (result.MessageType == WebSocketMessageType.Close) break;

                message.Write(buffer, 0, result.Count);
                if (!result.EndOfMessage) continue;

                var payload = message.ToArray();
                message.SetLength(0);

                if (result.MessageType == WebSocketMessageType.Text)
                    HandleText(Encoding.UTF8.GetString(payload));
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
            ConnectionChanged?.Invoke(false);
            _hello?.TrySetException(new InvalidOperationException("connection closed"));
        }
    }

    private void HandleText(string text)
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
                        _hello?.TrySetResult(Hello);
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

    public async Task DisconnectAsync()
    {
        _cts?.Cancel();
        _cts = null;

        var ws = _ws;
        _ws = null;
        if (ws == null) return;

        try
        {
            if (ws.State == WebSocketState.Open)
                await ws.CloseAsync(WebSocketCloseStatus.NormalClosure, "bye", CancellationToken.None);
        }
        catch { /* already gone */ }
        ws.Dispose();
    }

    public async ValueTask DisposeAsync()
    {
        await DisconnectAsync();
        _sendLock.Dispose();
    }
}
