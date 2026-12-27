// SPDX-License-Identifier: GPL-3.0-or-later
using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace SdrScan.Wpf;

public sealed class ScanEntryVm : INotifyPropertyChanged
{
    private string _kind = "freq";
    private double? _freqMhz = 145.5;
    private double? _startMhz;
    private double? _endMhz;
    private double _stepKhz = 12.5;
    private string _mode = "nfm";
    private string? _name;
    private bool _enabled = true;
    private bool _bandSearch;

    public string Kind
    {
        get => _kind;
        set
        {
            if (_kind == value) return;
            _kind = value;
            Raise();
            Raise(nameof(IsFreq));
            Raise(nameof(IsRange));
        }
    }

    public bool IsFreq => _kind == "freq";
    public bool IsRange => _kind == "range";

    public double? FreqMhz { get => _freqMhz; set { _freqMhz = value; Raise(); } }
    public double? StartMhz { get => _startMhz; set { _startMhz = value; Raise(); } }
    public double? EndMhz { get => _endMhz; set { _endMhz = value; Raise(); } }
    public double StepKhz { get => _stepKhz; set { _stepKhz = value; Raise(); } }
    public string Mode { get => _mode; set { _mode = value; Raise(); } }
    public string? Name { get => _name; set { _name = value; Raise(); } }
    public bool Enabled { get => _enabled; set { if (_enabled == value) return; _enabled = value; Raise(); } }
    /// <summary>Scan the entire receiver span around a single frequency (freq entries only).</summary>
    public bool BandSearch { get => _bandSearch; set { if (_bandSearch == value) return; _bandSearch = value; Raise(); } }

    public ScanEntry ToDto() => new()
    {
        Kind = Kind,
        Freq = Kind == "freq" && FreqMhz.HasValue ? (long)Math.Round(FreqMhz.Value * 1e6) : null,
        Start = Kind == "range" && StartMhz.HasValue ? (long)Math.Round(StartMhz.Value * 1e6) : null,
        End = Kind == "range" && EndMhz.HasValue ? (long)Math.Round(EndMhz.Value * 1e6) : null,
        Step = Math.Max(1000, (long)Math.Round(StepKhz * 1000)),
        Mode = Mode,
        Name = string.IsNullOrWhiteSpace(Name) ? null : Name,
        Enabled = Enabled,
        BandSearch = Kind == "freq" && BandSearch,
    };

    public static ScanEntryVm FromDto(ScanEntry entry) => new()
    {
        Kind = entry.Kind,
        FreqMhz = entry.Freq.HasValue ? entry.Freq.Value / 1e6 : null,
        StartMhz = entry.Start.HasValue ? entry.Start.Value / 1e6 : null,
        EndMhz = entry.End.HasValue ? entry.End.Value / 1e6 : null,
        StepKhz = entry.Step / 1000.0,
        Mode = entry.Mode,
        Name = entry.Name,
        Enabled = entry.Enabled,
        BandSearch = entry.Kind == "freq" && entry.BandSearch,
    };

    public event PropertyChangedEventHandler? PropertyChanged;

    private void Raise([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
