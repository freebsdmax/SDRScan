// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Net.Http;
using System.Reflection;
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

/// <summary>
/// Checks the public GitHub Releases feed for a newer SDR Scan version.
/// Nothing is downloaded or installed automatically: the UI only offers to
/// open the release page / the matching installer in the browser.
/// </summary>
public static class UpdateChecker
{
    public const string Repo = "freebsdmax/SDRScan";

    private static readonly HttpClient Http = CreateClient();

    private static HttpClient CreateClient()
    {
        var client = new HttpClient { Timeout = TimeSpan.FromSeconds(8) };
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

    /// <summary>Returns &gt;0 when a is newer, &lt;0 when b is newer, 0 when equal.</summary>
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
        var parts = (text ?? "").Trim().TrimStart('v', 'V').Split('.', '-', '+');
        var result = new int[4];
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
        foreach (var raw in (text ?? "").Trim())
        {
            var ch = char.ToLowerInvariant(raw);
            if (ch >= 'a' && ch <= 'z') return Math.Clamp(ch - 'a' + 1, 1, 99);
            if (ch >= '0' && ch <= '9') return Math.Clamp(ch - '0' + 1, 1, 99);
        }
        return 0;
    }

    /// <summary>
    /// Queries GitHub for the latest release. Returns null when the app is up to
    /// date, there are no releases yet, or the network is unavailable.
    /// </summary>
    /// <param name="assetName">Preferred asset file name for the current platform.</param>
    public static async Task<UpdateInfo?> CheckAsync(string assetName, CancellationToken ct = default)
    {
        try
        {
            using var response = await Http
                .GetAsync($"https://api.github.com/repos/{Repo}/releases/latest", ct)
                .ConfigureAwait(false);
            if (!response.IsSuccessStatusCode) return null;

            var json = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;

            var tag = root.TryGetProperty("tag_name", out var tagEl) ? tagEl.GetString() ?? "" : "";
            if (tag.Length == 0) return null;
            var version = tag.TrimStart('v', 'V');
            if (CompareVersions(version, CurrentVersion) <= 0) return null;

            var page = root.TryGetProperty("html_url", out var htmlEl) ? htmlEl.GetString() ?? "" : "";
            var body = root.TryGetProperty("body", out var bodyEl) ? bodyEl.GetString() ?? "" : "";
            var download = page;

            if (root.TryGetProperty("assets", out var assets) && assets.ValueKind == JsonValueKind.Array)
            {
                foreach (var asset in assets.EnumerateArray())
                {
                    var name = asset.TryGetProperty("name", out var nameEl) ? nameEl.GetString() ?? "" : "";
                    if (!string.Equals(name, assetName, StringComparison.OrdinalIgnoreCase)) continue;
                    if (asset.TryGetProperty("browser_download_url", out var urlEl))
                        download = urlEl.GetString() ?? page;
                    break;
                }
            }

            return new UpdateInfo
            {
                Version = version,
                Tag = tag,
                PageUrl = page,
                DownloadUrl = string.IsNullOrEmpty(download) ? page : download,
                Notes = Shorten(body),
            };
        }
        catch
        {
            return null;
        }
    }

    private static string Shorten(string? body)
    {
        var text = (body ?? "").Replace("\r\n", "\n").Trim();
        if (text.Length > 1400) text = text[..1400].TrimEnd() + "…";
        return text;
    }
}
