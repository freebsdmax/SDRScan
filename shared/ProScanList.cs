// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;

namespace SdrScan.Shared;

/// <summary>One channel from a ProScan frequency list.</summary>
public sealed class ProScanChannel
{
    public string Name { get; set; } = "";
    public long FrequencyHz { get; set; }
    public bool Avoid { get; set; }
}

/// <summary>Neutral entry used to expand scan profiles before exporting.</summary>
public sealed class ProScanSourceEntry
{
    public string Kind { get; set; } = "freq";
    public long? Freq { get; set; }
    public long? Start { get; set; }
    public long? End { get; set; }
    public long Step { get; set; } = 12_500;
    public string? Name { get; set; }
    public bool Enabled { get; set; } = true;
}

/// <summary>
/// Import/export of ProScan frequency lists (the CSV/HTML "export list"
/// produced by ProScan for SDS100/SDS200 scanners).
///
/// Understood layout:
///   Channel Name,Avoid,Frequency
///   "MP Marina 02.12.26","Off","112.300000"
///
/// Export reproduces the same sections as ProScan: header, Number Tags,
/// Favorites/Systems/Department and the Channel table.
/// </summary>
public static class ProScanList
{
    public const string ImportFilter =
        "ProScan (*.csv;*.html;*.htm)|*.csv;*.html;*.htm|CSV (*.csv)|*.csv|HTML (*.html)|*.html|Усі файли (*.*)|*.*";

    public const string ExportFilter =
        "ProScan CSV (*.csv)|*.csv|ProScan HTML (*.html)|*.html";

    private const int MaxExportChannels = 10_000;

    // ---------------------------------------------------------------- import

    public static List<ProScanChannel> Import(string path)
    {
        var text = ReadText(path);
        var isHtml = path.EndsWith(".html", StringComparison.OrdinalIgnoreCase) ||
                     path.EndsWith(".htm", StringComparison.OrdinalIgnoreCase) ||
                     text.TrimStart().StartsWith("<", StringComparison.Ordinal);

        var channels = isHtml ? ParseHtml(text) : ParseCsv(text);
        if (channels.Count == 0 && isHtml)
            channels = ParseCsv(StripTags(text));

        if (channels.Count == 0)
            throw new FormatException(
                "У файлі не знайдено таблицю з колонками «Channel Name» і «Frequency».");

        return channels;
    }

    private static string ReadText(string path)
    {
        using var reader = new StreamReader(path, Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
        return reader.ReadToEnd();
    }

    private static List<ProScanChannel> ParseCsv(string text)
    {
        var lines = text.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n');
        var result = new List<ProScanChannel>();

        for (var header = 0; header < lines.Length; header++)
        {
            if (string.IsNullOrWhiteSpace(lines[header])) continue;

            var head = SplitCsv(lines[header]);
            var nameCol = IndexOf(head, "Channel Name");
            if (nameCol < 0) nameCol = IndexOf(head, "Name");
            var freqCol = IndexOf(head, "Frequency");
            if (freqCol < 0) freqCol = IndexOf(head, "Freq");

            if (freqCol < 0) continue;

            var avoidCol = IndexOf(head, "Avoid");
            if (avoidCol < 0) avoidCol = IndexOf(head, "Lockout");

            for (var i = header + 1; i < lines.Length; i++)
            {
                if (string.IsNullOrWhiteSpace(lines[i])) break;

                var cells = SplitCsv(lines[i]);
                if (cells.Count <= freqCol) continue;
                if (!TryParseMhz(cells[freqCol], out var hz)) continue;

                var name = nameCol >= 0 && cells.Count > nameCol ? cells[nameCol].Trim() : "";
                var avoid = avoidCol >= 0 && cells.Count > avoidCol &&
                            cells[avoidCol].Trim().Equals("On", StringComparison.OrdinalIgnoreCase);

                result.Add(new ProScanChannel
                {
                    Name = name,
                    FrequencyHz = hz,
                    Avoid = avoid,
                });
            }

            return result;
        }

        return result;
    }

    private static List<ProScanChannel> ParseHtml(string text)
    {
        var result = new List<ProScanChannel>();

        // ProScan nests tables, which makes <table>...</table> blocks unreliable.
        // Scan every row instead and start after the row that holds the real
        // channel header.
        var rows = Regex.Matches(text, @"<tr\b.*?</tr>",
            RegexOptions.IgnoreCase | RegexOptions.Singleline);

        var headerIndex = -1;
        var nameCol = -1;
        var freqCol = -1;
        var avoidCol = -1;

        for (var r = 0; r < rows.Count; r++)
        {
            var cells = NonEmpty(Cells(rows[r].Value));
            var name = IndexOf(cells, "Channel Name");
            if (name < 0) name = IndexOf(cells, "Name");
            var freq = IndexOf(cells, "Frequency");
            if (freq < 0) freq = IndexOf(cells, "Freq");
            if (name < 0 || freq < 0) continue;

            headerIndex = r;
            nameCol = name;
            freqCol = freq;
            avoidCol = IndexOf(cells, "Avoid");
            if (avoidCol < 0) avoidCol = IndexOf(cells, "Lockout");
            break;
        }

        if (headerIndex < 0) return result;

        for (var r = headerIndex + 1; r < rows.Count; r++)
        {
            // ProScan adds empty spacer cells to the header only, so compare the
            // non-empty cells of every row.
            var cells = NonEmpty(Cells(rows[r].Value));
            if (cells.Any(c => c.Equals("Channel Name", StringComparison.OrdinalIgnoreCase)))
                break;
            if (cells.Count <= freqCol) continue;
            if (!TryParseMhz(cells[freqCol], out var hz)) continue;

            var name = cells.Count > nameCol ? cells[nameCol].Trim() : "";
            var avoid = avoidCol >= 0 && cells.Count > avoidCol &&
                        cells[avoidCol].Trim().Equals("On", StringComparison.OrdinalIgnoreCase);

            result.Add(new ProScanChannel
            {
                Name = name,
                FrequencyHz = hz,
                Avoid = avoid,
            });
        }

        return result;
    }

    private static List<string> NonEmpty(List<string> cells) =>
        cells.Where(c => c.Length > 0).ToList();

    private static List<string> Cells(string row)
    {
        var cells = new List<string>();
        foreach (Match cell in Regex.Matches(row, @"<t[hd]\b[^>]*>(.*?)</t[hd]>",
                     RegexOptions.IgnoreCase | RegexOptions.Singleline))
        {
            var value = Regex.Replace(cell.Groups[1].Value, @"<[^>]+>", " ");
            value = WebUtility.HtmlDecode(value).Replace('\u00a0', ' ');
            cells.Add(Regex.Replace(value, @"\s+", " ").Trim());
        }

        return cells;
    }

    private static string StripTags(string html) =>
        WebUtility.HtmlDecode(Regex.Replace(html, @"<[^>]+>", " "));

    private static List<string> SplitCsv(string line)
    {
        var fields = new List<string>();
        var field = new StringBuilder();
        var quoted = false;

        for (var i = 0; i < line.Length; i++)
        {
            var ch = line[i];
            if (quoted)
            {
                if (ch == '"')
                {
                    if (i + 1 < line.Length && line[i + 1] == '"')
                    {
                        field.Append('"');
                        i++;
                    }
                    else
                    {
                        quoted = false;
                    }
                }
                else
                {
                    field.Append(ch);
                }
            }
            else if (ch == '"')
            {
                quoted = true;
            }
            else if (ch == ',')
            {
                fields.Add(field.ToString());
                field.Clear();
            }
            else
            {
                field.Append(ch);
            }
        }

        fields.Add(field.ToString());
        return fields;
    }

    private static int IndexOf(List<string> cells, string name)
    {
        for (var i = 0; i < cells.Count; i++)
        {
            if (cells[i].Trim().Equals(name, StringComparison.OrdinalIgnoreCase))
                return i;
        }

        return -1;
    }

    private static bool TryParseMhz(string text, out long hz)
    {
        hz = 0;
        var clean = text.Trim().Replace(',', '.').Replace("MHz", "", StringComparison.OrdinalIgnoreCase).Trim();
        if (!double.TryParse(clean, NumberStyles.Float, CultureInfo.InvariantCulture, out var mhz))
            return false;
        if (mhz < 0.1 || mhz > 2000)
            return false;

        hz = (long)Math.Round(mhz * 1e6);
        return hz >= 100_000 && hz <= 2_000_000_000;
    }

    // ---------------------------------------------------------------- expand

    /// <summary>
    /// Turns scan-profile entries (single frequencies and ranges) into discrete
    /// ProScan channels.  Ranges are expanded by their step.
    /// </summary>
    public static List<ProScanChannel> Expand(
        IEnumerable<ProScanSourceEntry> entries, out int skippedRanges)
    {
        skippedRanges = 0;
        var channels = new List<ProScanChannel>();

        foreach (var entry in entries)
        {
            if (entry.Kind == "freq" && entry.Freq is > 0)
            {
                channels.Add(new ProScanChannel
                {
                    Name = string.IsNullOrWhiteSpace(entry.Name)
                        ? DefaultName(entry.Freq.Value)
                        : entry.Name!.Trim(),
                    FrequencyHz = entry.Freq.Value,
                    Avoid = !entry.Enabled,
                });
                continue;
            }

            if (entry.Kind != "range" || entry.Start is null || entry.End is null ||
                entry.End <= entry.Start || entry.Step < 1000)
            {
                skippedRanges++;
                continue;
            }

            var count = (entry.End.Value - entry.Start.Value) / entry.Step + 1;
            if (count <= 0 || channels.Count + count > MaxExportChannels)
            {
                skippedRanges++;
                continue;
            }

            for (var hz = entry.Start.Value; hz <= entry.End.Value; hz += entry.Step)
            {
                var label = string.IsNullOrWhiteSpace(entry.Name)
                    ? DefaultName(hz)
                    : $"{entry.Name!.Trim()} {FormatMhz(hz)}";
                channels.Add(new ProScanChannel
                {
                    Name = label,
                    FrequencyHz = hz,
                    Avoid = !entry.Enabled,
                });
            }
        }

        return channels;
    }

    /// <summary>
    /// True when the frequency is already covered by a single entry or by a
    /// range with a matching step.  Used to append new channels without
    /// duplicating what is already in the profile.
    /// </summary>
    public static bool Covers(IEnumerable<ProScanSourceEntry> entries, long hz)
    {
        foreach (var entry in entries)
        {
            if (entry.Kind == "freq" && entry.Freq is { } freq && Math.Abs(freq - hz) < 1)
                return true;

            if (entry.Kind != "range" || entry.Start is not { } start ||
                entry.End is not { } end || entry.Step <= 0)
                continue;

            if (hz >= start && hz <= end && (hz - start) % entry.Step == 0)
                return true;
        }

        return false;
    }

    public static string GuessMode(long hz)
    {
        var mhz = hz / 1e6;
        // Civil and military aviation airband uses AM.
        if (mhz >= 108.0 && mhz <= 137.0) return "am";
        if (mhz >= 225.0 && mhz <= 400.0) return "am";
        return "nfm";
    }

    public static string DefaultName(long hz) => $"{FormatMhz(hz)} MHz";

    public static string FormatMhz(long hz) =>
        (hz / 1e6).ToString("0.0000", CultureInfo.InvariantCulture);

    // ---------------------------------------------------------------- export

    public static void Export(
        string path, string profileName, IReadOnlyList<ProScanChannel> channels, DateTime when)
    {
        if (path.EndsWith(".html", StringComparison.OrdinalIgnoreCase) ||
            path.EndsWith(".htm", StringComparison.OrdinalIgnoreCase))
        {
            WriteText(path, BuildHtml(profileName, channels, when));
        }
        else
        {
            WriteText(path, BuildCsv(profileName, channels, when));
        }
    }

    private static void WriteText(string path, string text)
    {
        var dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        File.WriteAllText(path, text, new UTF8Encoding(encoderShouldEmitUTF8Identifier: true));
    }

    private static string BuildCsv(
        string profileName, IReadOnlyList<ProScanChannel> channels, DateTime when)
    {
        var sb = new StringBuilder();
        sb.AppendLine("ProScan");
        sb.AppendLine();
        sb.AppendLine($"Date Generated: {when:dd/MM/yy}  {when:HH:mm:ss}");
        sb.AppendLine("Scanner Type: SDS200");
        sb.AppendLine($"Database File: {profileName}.cfg");
        sb.AppendLine();
        sb.AppendLine("Number Tags");
        sb.AppendLine("Favorite #,Favorite Name,System #,System Name,Channel #,Channel Name");
        sb.AppendLine("\"None\",\"Favorite 001\",\"None\",\"\",\"None\",\"\"");
        foreach (var channel in channels)
        {
            sb.AppendLine($"\"None\",\"Favorite 001\",\"None\",\"System 001\",\"None\",{Quote(channel.Name)}");
        }

        sb.AppendLine();
        sb.AppendLine("Favorites / Systems");
        sb.AppendLine("Favorite Name,Location Control,Quick Key,Number Tag");
        sb.AppendLine("\"Favorite 001\",\"Off\",\"None\",\"None\"");
        sb.AppendLine();
        sb.AppendLine("System Name,Type,Avoid,Quick Key,Number Tag");
        sb.AppendLine("\"System 001\",\"Conventional\",\"Off\",\"None\",\"None\"");
        sb.AppendLine();
        sb.AppendLine("Department Name,Avoid,Quick Key");
        sb.AppendLine("\"Department 0001\",\"Off\",\"None\"");
        sb.AppendLine();
        sb.AppendLine("Channel Name,Avoid,Frequency");
        foreach (var channel in channels)
        {
            var avoid = channel.Avoid ? "On" : "Off";
            var name = string.IsNullOrWhiteSpace(channel.Name)
                ? DefaultName(channel.FrequencyHz)
                : channel.Name;
            sb.AppendLine($"{Quote(name)},{Quote(avoid)},\"{FormatMhz(channel.FrequencyHz)}\"");
        }

        sb.AppendLine();
        return sb.ToString();
    }

    private static string BuildHtml(
        string profileName, IReadOnlyList<ProScanChannel> channels, DateTime when)
    {
        var sb = new StringBuilder();
        sb.AppendLine("<html>");
        sb.AppendLine("<head>");
        sb.AppendLine("<meta charset='utf-8'>");
        sb.AppendLine("<title>ProScan</title>");
        sb.AppendLine("<style type='text/css'>");
        sb.AppendLine("body { font-family: Verdana,Arial,Helvetica,sans-serif; background-color:#FFFFFF; }");
        sb.AppendLine("th { text-align:left; font-size:13px; padding:3px 12px 3px 0; }");
        sb.AppendLine("td { text-align:left; font-size:13px; padding:1px 12px 1px 0; }");
        sb.AppendLine("h1 { font-size:18px; color:#0000FF; }");
        sb.AppendLine("h2 { font-size:15px; color:#0000FF; margin-top:18px; }");
        sb.AppendLine("</style>");
        sb.AppendLine("</head>");
        sb.AppendLine("<body>");
        sb.AppendLine("<h1>ProScan</h1>");
        sb.AppendLine($"<div>Date Generated:&nbsp;&nbsp;{when:dd/MM/yy} {when:HH:mm:ss}</div>");
        sb.AppendLine("<div>Scanner Type: SDS200</div>");
        sb.AppendLine($"<div>Database File: {WebUtility.HtmlEncode(profileName)}.cfg</div>");

        sb.AppendLine("<h2>Number Tags</h2>");
        sb.AppendLine("<table>");
        sb.AppendLine("<tr><th>Favorite #</th><th>Favorite Name</th><th>System #</th>" +
                      "<th>System Name</th><th>Channel #</th><th>Channel Name</th></tr>");
        sb.AppendLine("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td><td></td>" +
                      "<td>None</td><td></td></tr>");
        foreach (var channel in channels)
        {
            sb.AppendLine("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td>" +
                          "<td>System 001</td><td>None</td>" +
                          $"<td>{WebUtility.HtmlEncode(channel.Name)}</td></tr>");
        }

        sb.AppendLine("</table>");

        sb.AppendLine("<h2>Favorites / Systems</h2>");
        sb.AppendLine("<table>");
        sb.AppendLine("<tr><th>Favorite Name</th><th>Location Control</th><th>Quick Key</th>" +
                      "<th>Number Tag</th></tr>");
        sb.AppendLine("<tr><td>Favorite 001</td><td>Off</td><td>None</td><td>None</td></tr>");
        sb.AppendLine("<tr><th>System Name</th><th>Type</th><th>Avoid</th><th>Quick Key</th>" +
                      "<th>Number Tag</th></tr>");
        sb.AppendLine("<tr><td>System 001</td><td>Conventional</td><td>Off</td><td>None</td>" +
                      "<td>None</td></tr>");
        sb.AppendLine("<tr><th>Department Name</th><th>Avoid</th><th>Quick Key</th></tr>");
        sb.AppendLine("<tr><td>Department 0001</td><td>Off</td><td>None</td></tr>");
        sb.AppendLine("</table>");

        sb.AppendLine("<h2>Channels</h2>");
        sb.AppendLine("<table>");
        sb.AppendLine("<tr><th>Channel Name</th><th>Avoid</th><th>Frequency</th></tr>");
        foreach (var channel in channels)
        {
            var name = string.IsNullOrWhiteSpace(channel.Name)
                ? DefaultName(channel.FrequencyHz)
                : channel.Name;
            var avoid = channel.Avoid ? "On" : "Off";
            sb.AppendLine($"<tr><td>{WebUtility.HtmlEncode(name)}</td><td>{avoid}</td>" +
                          $"<td>{FormatMhz(channel.FrequencyHz)}</td></tr>");
        }

        sb.AppendLine("</table>");
        sb.AppendLine("</body>");
        sb.AppendLine("</html>");
        return sb.ToString();
    }

    private static string Quote(string value) =>
        "\"" + (value ?? "").Replace("\"", "\"\"") + "\"";
}
