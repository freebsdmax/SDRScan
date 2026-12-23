// SPDX-License-Identifier: GPL-3.0-or-later
using SdrScan.Shared;

var csv = args.Length > 0 ? args[0] : @"D:\Downloads\частоти.csv";
var html = args.Length > 1 ? args[1] : @"D:\Downloads\частоти.html";

static void Dump(string label, List<ProScanChannel> list)
{
    Console.WriteLine($"{label}: {list.Count} channels");
    foreach (var ch in list.Take(3))
        Console.WriteLine($"   {ch.FrequencyHz,12}  {ch.Name}  avoid={ch.Avoid}");
    if (list.Count > 3)
    {
        var last = list[^1];
        Console.WriteLine($"   {last.FrequencyHz,12}  {last.Name}  avoid={last.Avoid}");
    }
    var am = list.Count(c => ProScanList.GuessMode(c.FrequencyHz) == "am");
    Console.WriteLine($"   AM: {am}, NFM: {list.Count - am}, avoid: {list.Count(c => c.Avoid)}");
}

var fromCsv = ProScanList.Import(csv);
Dump("CSV import", fromCsv);

var fromHtml = ProScanList.Import(html);
Dump("HTML import", fromHtml);

var same = fromCsv.Count == fromHtml.Count &&
           fromCsv.Zip(fromHtml).All(p =>
               p.First.FrequencyHz == p.Second.FrequencyHz &&
               p.First.Name == p.Second.Name &&
               p.First.Avoid == p.Second.Avoid);
Console.WriteLine($"CSV == HTML: {same}");

var temp = Path.Combine(Path.GetTempPath(), "sdrscan-proscan-test");
Directory.CreateDirectory(temp);
var outCsv = Path.Combine(temp, "export.csv");
var outHtml = Path.Combine(temp, "export.html");
ProScanList.Export(outCsv, "test", fromCsv, new DateTime(2026, 12, 13, 15, 30, 0));
ProScanList.Export(outHtml, "test", fromCsv, new DateTime(2026, 12, 13, 15, 30, 0));

var backCsv = ProScanList.Import(outCsv);
var backHtml = ProScanList.Import(outHtml);
Console.WriteLine($"roundtrip CSV: {backCsv.Count}, HTML: {backHtml.Count}");

var roundOk = backCsv.Count == fromCsv.Count &&
              backCsv.Zip(fromCsv).All(p =>
                  p.First.FrequencyHz == p.Second.FrequencyHz &&
                  p.First.Name == p.Second.Name &&
                  p.First.Avoid == p.Second.Avoid);
Console.WriteLine($"roundtrip identical: {roundOk}");

var expanded = ProScanList.Expand(new[]
{
    new ProScanSourceEntry { Kind = "freq", Freq = 145_500_000, Name = "VHF" },
    new ProScanSourceEntry
    {
        Kind = "range", Start = 446_006_250, End = 446_193_750, Step = 12_500, Name = "dPMR",
    },
}, out var skipped);
Console.WriteLine($"expand: {expanded.Count} channels, skipped ranges: {skipped}");
Console.WriteLine($"   first range channel: {expanded[1].Name} = {expanded[1].FrequencyHz}");

var profile = new[]
{
    new ProScanSourceEntry { Kind = "freq", Freq = 112_300_000, Name = "tower" },
    new ProScanSourceEntry
    {
        Kind = "range", Start = 144_000_000, End = 146_000_000, Step = 125_000, Name = "VHF",
    },
};
Console.WriteLine($"covers 112.3 MHz (exact): {ProScanList.Covers(profile, 112_300_000)}");
Console.WriteLine($"covers 145.5 MHz (in range): {ProScanList.Covers(profile, 145_500_000)}");
Console.WriteLine($"covers 145.5125 MHz (off step): {ProScanList.Covers(profile, 145_512_500)}");
Console.WriteLine($"covers 120.0 MHz (new): {ProScanList.Covers(profile, 120_000_000)}");

Console.WriteLine($"files: {outCsv}");
Console.WriteLine($"       {outHtml}");
