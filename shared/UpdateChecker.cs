// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.IO;
using System.Net.Http;
using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace SdrScan.Shared;

/// <summary>Information about a newer release published on GitHub.</summary>
public sealed class UpdateInfo
{
    public string Version { get; init; } = "";
    public string Tag { get; init; } = "";
    public string PageUrl { get; init; } = "";
    public string DownloadUrl { get; init; } = "";
    public string Notes { get; init; } = "";
}

/// <summary>Best release of one update channel (stable or beta) for a platform asset.</summary>
public sealed class UpdateChannelInfo
{
    public string Channel { get; init; } = "";
    public bool Available { get; init; }
    /// <summary>True when the newest release equals the current version and can be reinstalled over it.</summary>
    public bool Reinstall { get; init; }
    public string Version { get; init; } = "";
    public string Tag { get; init; } = "";
    public bool Prerelease { get; init; }
    public string PageUrl { get; init; } = "";
    public string Notes { get; init; } = "";
    public string AssetName { get; init; } = "";
    public string DownloadUrl { get; init; } = "";
    public long AssetSize { get; init; }
    public string ChecksumUrl { get; init; } = "";
    /// <summary>Empty when available; otherwise "up_to_date", "no_asset" or "no_releases".</summary>
    public string Reason { get; init; } = "";
    public string PublishedAt { get; init; } = "";
}

/// <summary>Release check result for both channels.</summary>
public sealed class UpdateCheckResult
{
    public string Current { get; init; } = "";
    public string AssetName { get; init; } = "";
    public Dictionary<string, UpdateChannelInfo> Channels { get; init; } =
        new(StringComparer.OrdinalIgnoreCase);
}

/// <summary>A user-presentable update failure (network, checksum, launcher, ...).</summary>
public sealed class UpdateCheckException : Exception
{
    public UpdateCheckException(string message, Exception? inner = null) : base(message, inner) { }
}

/// <summary>
/// Checks the public GitHub Releases feed for newer SDR Scan versions on the
/// stable and beta channels, and provides download/checksum helpers.
/// </summary>
public static class UpdateChecker
{
    public const string Repo = "freebsdmax/SDRScan";
    public const string StableChannel = "stable";
    public const string BetaChannel = "beta";
    public const string ChecksumAssetName = "SHA256-distrib.txt";

    private const long MaxDownloadBytes = 400L * 1024 * 1024;

    private static readonly HttpClient Http = CreateClient(TimeSpan.FromSeconds(8));
    private static readonly HttpClient DownloadHttp = CreateClient(TimeSpan.FromMinutes(15));

    private static HttpClient CreateClient(TimeSpan timeout)
    {
        var client = new HttpClient { Timeout = timeout };
        client.DefaultRequestHeaders.UserAgent.ParseAdd("SDR-Scan-Updater");
        client.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
        return client;
    }

    public static string CurrentVersion
    {
        get
        {
            var asm = Assembly.GetEntryAssembly();
            var informational = asm?
                .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?
                .InformationalVersion;
            if (!string.IsNullOrWhiteSpace(informational))
            {
                var text = informational.Split('+')[0].Trim();
                if (text.Length > 0 && char.IsDigit(text[0])) return text;
            }
            var v = asm?.GetName().Version ?? new Version(0, 0, 0);
            return $"{v.Major}.{Math.Max(v.Minor, 0)}.{Math.Max(v.Build, 0)}";
        }
    }

    /// <summary>Returns &gt;0 when a is newer, &lt;0 when b is newer, 0 when equal.
    /// A stable version (0.2.6) ranks above a letter beta of the same version (0.2.6f).</summary>
    public static int CompareVersions(string a, string b)
    {
        var pa = Parse(a);
        var pb = Parse(b);
        for (var i = 0; i < 4; i++)
        {
            var cmp = pa[i].CompareTo(pb[i]);
            if (cmp != 0) return cmp;
        }
        return 0;
    }

    private static int[] Parse(string? text)
    {
        var clean = (text ?? "").Trim().TrimStart('v', 'V');
        var plus = clean.IndexOf('+');
        if (plus >= 0) clean = clean[..plus];
        var parts = clean.Split('.', '-');
        var result = new int[4];
        result[3] = 99; // stable ranks above same-version letter betas
        for (var i = 0; i < 3 && i < parts.Length; i++)
        {
            var chunk = parts[i].Trim();
            var digits = 0;
            while (digits < chunk.Length && char.IsDigit(chunk[digits])) digits++;
            int.TryParse(chunk[..digits], out result[i]);
            if (i == 2)
            {
                if (digits < chunk.Length) result[3] = SuffixRank(chunk[digits..]);
                else if (parts.Length > 3) result[3] = SuffixRank(parts[3]);
            }
        }
        return result;
    }

    private static int SuffixRank(string? text)
    {
        var value = (text ?? "").Trim();
        if (value.Length == 0) return 99; // stable
        foreach (var raw in value)
        {
            var ch = char.ToLowerInvariant(raw);
            if (ch >= 'a' && ch <= 'z') return Math.Clamp(ch - 'a' + 1, 1, 26);
            if (ch >= '0' && ch <= '9') return Math.Clamp(ch - '0' + 1, 1, 98);
        }
        return 98;
    }

    /// <summary>Beta / pre-release tags carry a letter suffix (0.2.5e, 1.0-rc).</summary>
    public static bool IsBetaVersion(string? text)
    {
        var raw = (text ?? "").Trim().TrimStart('v', 'V');
        if (raw.Length == 0) return false;
        foreach (var ch in raw)
            if (char.IsLetter(ch)) return true;
        return false;
    }

    /// <summary>Current channel for a version: beta when it has a letter suffix, else stable.</summary>
    public static string ChannelForVersion(string? text) =>
        IsBetaVersion(text) ? BetaChannel : StableChannel;

    /// <summary>
    /// Queries GitHub Releases (both channels) and returns the best release of
    /// each channel for <paramref name="assetName"/>. Throws
    /// <see cref="UpdateCheckException"/> with a user-presentable message when
    /// the feed cannot be loaded.
    /// </summary>
    public static async Task<UpdateCheckResult> CheckChannelsAsync(
        string assetName,
        string? currentVersion = null,
        CancellationToken ct = default)
    {
        var current = string.IsNullOrWhiteSpace(currentVersion)
            ? CurrentVersion
            : currentVersion!.Trim();
        var releases = await FetchReleasesAsync(ct).ConfigureAwait(false);
        return new UpdateCheckResult
        {
            Current = current,
            AssetName = assetName,
            Channels = new Dictionary<string, UpdateChannelInfo>(StringComparer.OrdinalIgnoreCase)
            {
                [StableChannel] = SelectChannel(releases, StableChannel, current, assetName),
                [BetaChannel] = SelectChannel(releases, BetaChannel, current, assetName),
            },
        };
    }

    private static string ReleasesUrl()
    {
        var overrideUrl = Environment.GetEnvironmentVariable("SDRSCAN_UPDATE_API_URL")?.Trim();
        return !string.IsNullOrEmpty(overrideUrl)
            ? overrideUrl
            : $"https://api.github.com/repos/{Repo}/releases?per_page=30";
    }

    private static async Task<List<JsonElement>> FetchReleasesAsync(CancellationToken ct)
    {
        try
        {
            using var response = await Http.GetAsync(ReleasesUrl(), ct).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                throw new UpdateCheckException(
                    $"Не вдалося перевірити оновлення на GitHub: сервер відповів HTTP {(int)response.StatusCode}");
            }
            var json = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            using var doc = JsonDocument.Parse(json);
            if (doc.RootElement.ValueKind != JsonValueKind.Array)
                throw new UpdateCheckException("Некоректна відповідь GitHub Releases");
            var releases = new List<JsonElement>();
            foreach (var item in doc.RootElement.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.Object) releases.Add(item.Clone());
            }
            return releases;
        }
        catch (UpdateCheckException)
        {
            throw;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (OperationCanceledException ex)
        {
            throw new UpdateCheckException(
                "Не вдалося перевірити оновлення на GitHub: час очікування вичерпано", ex);
        }
        catch (Exception ex)
        {
            throw new UpdateCheckException($"Не вдалося перевірити оновлення на GitHub: {ex.Message}", ex);
        }
    }

    private static string GetString(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString() ?? ""
            : "";

    private static bool GetBool(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.True;

    private static JsonElement? FindAsset(JsonElement release, string assetName)
    {
        if (!release.TryGetProperty("assets", out var assets) || assets.ValueKind != JsonValueKind.Array)
            return null;
        foreach (var asset in assets.EnumerateArray())
        {
            if (asset.ValueKind != JsonValueKind.Object) continue;
            var name = GetString(asset, "name");
            if (string.Equals(name, assetName, StringComparison.OrdinalIgnoreCase))
                return asset;
        }
        return null;
    }

    private static UpdateChannelInfo SelectChannel(
        List<JsonElement> releases,
        string channel,
        string currentVersion,
        string assetName)
    {
        var candidates = new List<(JsonElement Release, string Version, bool Beta)>();
        foreach (var release in releases)
        {
            if (GetBool(release, "draft")) continue;
            var version = GetString(release, "tag_name").Trim().TrimStart('v', 'V');
            if (version.Length == 0) continue;
            var beta = GetBool(release, "prerelease") || IsBetaVersion(version);
            if (channel == StableChannel && beta) continue;
            candidates.Add((release, version, beta));
        }

        if (candidates.Count == 0)
        {
            return new UpdateChannelInfo
            {
                Channel = channel,
                Available = false,
                Reason = "no_releases",
                AssetName = assetName,
            };
        }

        // Highest version wins; GitHub's list order breaks ties.
        var bestIndex = 0;
        for (var i = 1; i < candidates.Count; i++)
        {
            if (CompareVersions(candidates[i].Version, candidates[bestIndex].Version) > 0)
                bestIndex = i;
        }

        var best = candidates[bestIndex];
        var page = GetString(best.Release, "html_url");
        var asset = FindAsset(best.Release, assetName);
        var checksumAsset = FindAsset(best.Release, ChecksumAssetName);
        var download = asset.HasValue ? GetString(asset.Value, "browser_download_url") : "";
        var checksumUrl = checksumAsset.HasValue ? GetString(checksumAsset.Value, "browser_download_url") : "";
        long size = 0;
        if (asset.HasValue &&
            asset.Value.TryGetProperty("size", out var sizeEl) &&
            sizeEl.ValueKind == JsonValueKind.Number &&
            sizeEl.TryGetInt64(out var parsedSize))
        {
            size = parsedSize;
        }

        string reason;
        var available = false;
        var reinstall = false;
        var cmp = CompareVersions(best.Version, currentVersion);
        if (cmp < 0)
        {
            reason = "up_to_date";
        }
        else if (cmp == 0)
        {
            // Same version as the installed one: allow reinstalling it on top
            // when the release has the asset.
            reason = "up_to_date";
            reinstall = download.Length > 0;
        }
        else if (download.Length == 0)
        {
            reason = "no_asset";
        }
        else
        {
            reason = "";
            available = true;
        }

        return new UpdateChannelInfo
        {
            Channel = channel,
            Available = available,
            Reinstall = reinstall,
            Version = best.Version,
            Tag = GetString(best.Release, "tag_name"),
            Prerelease = best.Beta,
            PageUrl = page,
            Notes = Shorten(GetString(best.Release, "body")),
            AssetName = assetName,
            DownloadUrl = download,
            AssetSize = size,
            ChecksumUrl = checksumUrl,
            Reason = reason,
            PublishedAt = GetString(best.Release, "published_at"),
        };
    }

    /// <summary>
    /// Queries GitHub for the latest release on the current version's channel.
    /// Returns null when the app is up to date, there are no releases yet, or
    /// the network is unavailable. Kept as a compatible wrapper around
    /// <see cref="CheckChannelsAsync"/>.
    /// </summary>
    /// <param name="assetName">Preferred asset file name for the current platform.</param>
    public static async Task<UpdateInfo?> CheckAsync(string assetName, CancellationToken ct = default)
    {
        try
        {
            var current = CurrentVersion;
            var channel = ChannelForVersion(current);
            var result = await CheckChannelsAsync(assetName, current, ct).ConfigureAwait(false);
            if (!result.Channels.TryGetValue(channel, out var entry) || !entry.Available) return null;
            var page = entry.PageUrl;
            return new UpdateInfo
            {
                Version = entry.Version,
                Tag = entry.Tag,
                PageUrl = page,
                DownloadUrl = string.IsNullOrEmpty(entry.DownloadUrl) ? page : entry.DownloadUrl,
                Notes = entry.Notes,
            };
        }
        catch
        {
            return null;
        }
    }

    /// <summary>
    /// Downloads <paramref name="url"/> to <paramref name="destinationPath"/>,
    /// reporting percentage progress (0..100) when the total size is known.
    /// </summary>
    public static async Task DownloadFileAsync(
        string url,
        string destinationPath,
        IProgress<double>? progress = null,
        CancellationToken ct = default)
    {
        if (string.IsNullOrWhiteSpace(url) ||
            !(url.StartsWith("https://", StringComparison.OrdinalIgnoreCase) ||
              url.StartsWith("http://", StringComparison.OrdinalIgnoreCase)))
        {
            throw new UpdateCheckException("Некоректне посилання на завантаження");
        }

        var directory = Path.GetDirectoryName(destinationPath);
        if (!string.IsNullOrEmpty(directory)) Directory.CreateDirectory(directory);
        var partPath = destinationPath + ".part";
        try
        {
            using var response = await DownloadHttp
                .GetAsync(url, HttpCompletionOption.ResponseHeadersRead, ct)
                .ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                throw new UpdateCheckException(
                    $"Помилка завантаження оновлення: сервер відповів HTTP {(int)response.StatusCode}");
            }

            var total = response.Content.Headers.ContentLength ?? 0;
            await using (var source = await response.Content.ReadAsStreamAsync(ct).ConfigureAwait(false))
            await using (var target = new FileStream(
                partPath, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 16, useAsync: true))
            {
                var buffer = new byte[1 << 16];
                long done = 0;
                var lastReport = -1.0;
                while (true)
                {
                    var read = await source.ReadAsync(buffer.AsMemory(0, buffer.Length), ct).ConfigureAwait(false);
                    if (read <= 0) break;
                    done += read;
                    if (done > MaxDownloadBytes) throw new UpdateCheckException("Файл оновлення завеликий");
                    await target.WriteAsync(buffer.AsMemory(0, read), ct).ConfigureAwait(false);
                    if (progress != null && total > 0)
                    {
                        var pct = Math.Clamp(done * 100.0 / total, 0, 100);
                        if (pct - lastReport >= 0.5 || done >= total)
                        {
                            lastReport = pct;
                            progress.Report(pct);
                        }
                    }
                }
            }

            File.Move(partPath, destinationPath, overwrite: true);
            progress?.Report(100);
        }
        catch (UpdateCheckException)
        {
            TryDelete(partPath);
            throw;
        }
        catch (OperationCanceledException)
        {
            TryDelete(partPath);
            throw;
        }
        catch (Exception ex)
        {
            TryDelete(partPath);
            throw new UpdateCheckException($"Помилка завантаження оновлення: {ex.Message}", ex);
        }
    }

    /// <summary>
    /// Fetches a sha256sum-style checksum list and returns the lower-case hex
    /// digest for <paramref name="assetName"/>, or null when the list is
    /// unavailable or does not mention the asset.
    /// </summary>
    public static async Task<string?> GetExpectedChecksumAsync(
        string checksumUrl,
        string assetName,
        CancellationToken ct = default)
    {
        if (string.IsNullOrWhiteSpace(checksumUrl)) return null;
        try
        {
            var text = await Http.GetStringAsync(checksumUrl, ct).ConfigureAwait(false);
            var target = (assetName ?? "").Trim().ToLowerInvariant();
            if (target.Length == 0) return null;
            foreach (var rawLine in text.Split('\n'))
            {
                var line = rawLine.Trim();
                if (line.Length < 65) continue;
                var isHex = true;
                for (var i = 0; i < 64; i++)
                {
                    if (!Uri.IsHexDigit(line[i]))
                    {
                        isHex = false;
                        break;
                    }
                }
                if (!isHex) continue;
                var digest = line[..64].ToLowerInvariant();
                var path = line[64..].Trim().TrimStart('*').Trim().Replace('\\', '/');
                if (string.Equals(path, target, StringComparison.OrdinalIgnoreCase) ||
                    path.EndsWith("/" + target, StringComparison.OrdinalIgnoreCase))
                {
                    return digest;
                }
            }
            return null;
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

    /// <summary>Computes the lower-case hex SHA-256 digest of a file.</summary>
    public static async Task<string> ComputeSha256Async(string path, CancellationToken ct = default)
    {
        await using var stream = new FileStream(
            path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 16, useAsync: true);
        var hash = await SHA256.HashDataAsync(stream, ct).ConfigureAwait(false);
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path)) File.Delete(path);
        }
        catch
        {
            // best effort
        }
    }

    private static string Shorten(string? body)
    {
        var text = (body ?? "").Replace("\r\n", "\n").Trim();
        if (text.Length > 1400) text = text[..1400].TrimEnd() + "…";
        return text;
    }
}
