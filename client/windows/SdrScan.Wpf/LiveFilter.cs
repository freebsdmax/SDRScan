// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Linq;

namespace SdrScan.Wpf;

/// <summary>
/// Streaming cleanup for live Spectrum audio (16 kHz mono PCM16).
/// Mirrors client/linux/sdrscan_gtk/live_filter.py and Android LiveFilter.kt.
/// </summary>
public sealed class LiveAudioFilter
{
    public const int SampleRate = 16000;
    private const double GateStrength = 0.6;
    private const double LimiterKnee = 0.75;
    private const double LimiterCeil = 0.95;
    private const int RingFrames = 125;
    private const int ProfileUpdateFrames = 16;
    private const int AgcBlock = 320;
    private static readonly double AgcAttack = Math.Exp(-0.02 / 0.02);
    private static readonly double AgcRelease = Math.Exp(-0.02 / 0.25);
    private static readonly double[] ButterQ = { 0.541196100146197, 1.306562964876377 };
    private const double NotchQMains = 20.0;
    private const double EqQ = 1.41;

    public static readonly (string Key, string Label)[] Modes =
    {
        ("off", "Вимкнено"),
        ("speech", "Очищення мовлення (як в аналізі)"),
        ("voice", "Голос / рація (300–3400 Гц)"),
        ("air", "Авіа / AM (150–3500 Гц)"),
        ("fm", "FM-мовлення (30–15000 Гц)"),
        ("custom", "Користувацький…"),
    };

    public static readonly string[] ModeKeys = Array.ConvertAll(Modes, m => m.Key);
    public static readonly string[] ModeLabels = Array.ConvertAll(Modes, m => m.Label);

    private static readonly Dictionary<string, (double Hp, double Lp)> Bands = new()
    {
        ["speech"] = (120.0, 3700.0),
        ["voice"] = (300.0, 3400.0),
        ["air"] = (150.0, 3500.0),
        ["fm"] = (30.0, 15000.0),
    };

    private sealed class BiquadState
    {
        public double B0, B1, B2, A1, A2, S1, S2;

        public BiquadState((double b0, double b1, double b2, double a1, double a2) c)
        {
            B0 = c.b0; B1 = c.b1; B2 = c.b2; A1 = c.a1; A2 = c.a2;
        }
    }

    private string _mode = "off";
    private AudioFilterSettings _custom = DefaultCustomSettings();
    private readonly List<BiquadState> _stages = new();

    // streaming STFT gate state (16 kHz => 512 samples, hop 128, 257 bins)
    private readonly int _nperseg;
    private readonly int _hop;
    private readonly int _bins;
    private readonly double[] _window;
    private readonly double[] _norm;
    private readonly double[] _inHist;
    private readonly double[] _ola;
    private readonly double[] _prevRaw;
    private readonly double[][] _ringMags;
    private readonly double[] _ringEnergies;
    private readonly List<double> _pending = new();
    private double _gateStrength = GateStrength;
    private double _alpha;
    private double _floor;
    private int _ringCount;
    private int _ringPos;
    private int _profileAge;
    private double[]? _noiseProfile;
    private bool _gate;
    private bool _declickOn;
    private bool _agcOn;
    private bool _customBypass;
    private double _agcTarget;
    private double _dcPrev2, _dcPrev1, _dcEma;
    private int _agcPos;
    private double _agcSum, _agcFrom, _agcTo;

    public string Mode => _mode;

    public AudioFilterSettings CustomSettings => _custom.Clone();

    public LiveAudioFilter(string? mode = "off", AudioFilterSettings? customSettings = null)
    {
        if (customSettings != null) _custom = NormalizeCustomSettings(customSettings);
        (_nperseg, _hop) = AudioFilter.StftParams(SampleRate);
        _bins = _nperseg / 2 + 1;
        _window = AudioFilter.Hann(_nperseg);
        _norm = new double[_hop];
        for (var j = 0; j < 4; j++)
            for (var i = 0; i < _hop; i++)
            {
                var w = _window[j * _hop + i];
                _norm[i] += w * w;
            }
        for (var i = 0; i < _hop; i++) _norm[i] = Math.Max(_norm[i], 1e-9);
        _inHist = new double[_nperseg];
        _ola = new double[_nperseg];
        _prevRaw = new double[_bins];
        _ringMags = new double[RingFrames][];
        for (var i = 0; i < RingFrames; i++) _ringMags[i] = new double[_bins];
        _ringEnergies = new double[RingFrames];
        _dcEma = 0.001;
        _agcFrom = 1.0;
        _agcTo = 1.0;
        SetMode(mode);
    }

    public static string NormalizeMode(string? mode)
    {
        var value = (mode ?? "off").Trim().ToLowerInvariant();
        return Array.IndexOf(ModeKeys, value) >= 0 ? value : "off";
    }

    /// <summary>Neutral custom filter: selecting Custom changes nothing until configured.</summary>
    public static AudioFilterSettings DefaultCustomSettings() => new AudioFilterSettings
    {
        Bypass = false,
        Preset = "custom",
        HighpassHz = 0.0,
        LowpassHz = 0.0,
        Notch50 = false,
        Notch60 = false,
        ToneNotch = false,
        ToneNotchHz = 3200.0,
        ToneNotchQ = 30.0,
        Denoise = false,
        DenoiseStrength = 0.6,
        Agc = false,
        AgcTargetDb = -16.0,
        Normalize = false,
        Declick = false,
        Eq = new double[AudioFilterSettings.EqBands],
    }.Sanitized();

    /// <summary>Sanitise saved custom live settings; migrate an untouched analysis-default copy.</summary>
    public static AudioFilterSettings NormalizeCustomSettings(AudioFilterSettings? settings)
    {
        if (settings == null) return DefaultCustomSettings();
        var s = settings.Sanitized();
        var untouchedDefault = s.Preset == "custom"
            && Math.Abs(s.HighpassHz - 120.0) < 0.01
            && Math.Abs(s.LowpassHz - 3700.0) < 0.01
            && s.Denoise && Math.Abs(s.DenoiseStrength - 0.6) < 0.01
            && s.Normalize
            && !s.Notch50 && !s.Notch60 && !s.ToneNotch && !s.Declick && !s.Agc
            && s.Eq.All(v => Math.Abs(v) < 0.01);
        return untouchedDefault ? DefaultCustomSettings() : s;
    }

    public void SetCustomSettings(AudioFilterSettings? settings)
    {
        _custom = NormalizeCustomSettings(settings);
        if (_mode == "custom") SetMode("custom");
    }

    private void AddBiquad(char kind, double f0, double q, double gainDb = 0.0)
    {
        _stages.Add(new BiquadState(AudioFilter.Coeffs(kind, f0, SampleRate, q, gainDb)));
    }

    private void BuildCustomStages(AudioFilterSettings s)
    {
        const double sr = SampleRate;
        const double limit = sr * 0.49;
        if (s.HighpassHz > 0.0 && s.HighpassHz < limit)
            foreach (var q in ButterQ) AddBiquad('h', s.HighpassHz, q);
        if (s.LowpassHz > 0.0 && s.LowpassHz < limit)
            foreach (var q in ButterQ) AddBiquad('l', s.LowpassHz, q);
        if (s.Notch50)
            for (var h = 1; h <= 4; h++)
            {
                var f = 50.0 * h;
                if (f < limit) { AddBiquad('n', f, NotchQMains); AddBiquad('n', f, NotchQMains); }
            }
        if (s.Notch60)
            for (var h = 1; h <= 4; h++)
            {
                var f = 60.0 * h;
                if (f < limit) { AddBiquad('n', f, NotchQMains); AddBiquad('n', f, NotchQMains); }
            }
        if (s.ToneNotch && s.ToneNotchHz >= 10.0 && s.ToneNotchHz < limit)
        {
            var q = Math.Max(1.0, Math.Min(200.0, s.ToneNotchQ));
            AddBiquad('n', s.ToneNotchHz, q);
            AddBiquad('n', s.ToneNotchHz, q);
        }
        for (var i = 0; i < AudioFilter.EqFreqs.Length && i < s.Eq.Length; i++)
        {
            var g = s.Eq[i];
            if (Math.Abs(g) >= 0.05 && AudioFilter.EqFreqs[i] < limit)
                AddBiquad('p', AudioFilter.EqFreqs[i], EqQ, g);
        }
    }

    private void ResetStreamState()
    {
        _pending.Clear();
        _dcPrev2 = 0.0;
        _dcPrev1 = 0.0;
        _dcEma = 0.001;
        _agcPos = 0;
        _agcSum = 0.0;
        _agcFrom = 1.0;
        _agcTo = 1.0;
    }

    private void ResetGateBuffers()
    {
        Array.Clear(_inHist);
        Array.Clear(_ola);
        Array.Clear(_prevRaw);
        for (var i = 0; i < RingFrames; i++)
        {
            Array.Clear(_ringMags[i]);
            _ringEnergies[i] = 0.0;
        }
        _ringCount = 0;
        _ringPos = 0;
        _profileAge = ProfileUpdateFrames;
        _noiseProfile = null;
        var strength = Math.Max(0.0, Math.Min(1.0, _gateStrength));
        _alpha = 1.0 + 2.0 * strength;
        _floor = Math.Max(0.02, 0.12 - 0.10 * strength);
    }

    public void SetMode(string? mode, AudioFilterSettings? customSettings = null)
    {
        if (customSettings != null) _custom = NormalizeCustomSettings(customSettings);
        mode = NormalizeMode(mode);
        _mode = mode;
        _stages.Clear();
        _declickOn = false;
        _agcOn = false;
        _customBypass = false;
        _gate = false;
        ResetStreamState();
        if (mode == "off") return;

        if (mode == "custom")
        {
            var s = _custom;
            _customBypass = s.Bypass;
            BuildCustomStages(s);
            _declickOn = s.Declick;
            _gateStrength = s.DenoiseStrength;
            _gate = s.Denoise;
            _agcOn = s.Agc;
            _agcTarget = Math.Pow(10.0, s.AgcTargetDb / 20.0);
            ResetGateBuffers();
            return;
        }

        var (hp, lp) = Bands.TryGetValue(mode, out var band) ? band : (20.0, 0.0);
        const double sr = SampleRate;
        var limit = sr * 0.49;
        if (hp > 0.0 && hp < limit) foreach (var q in ButterQ) AddBiquad('h', hp, q);
        if (lp > 0.0 && lp < limit) foreach (var q in ButterQ) AddBiquad('l', lp, q);
        _gateStrength = GateStrength;
        ResetGateBuffers();
        _gate = mode == "speech";
    }

    private double[] RunBiquads(double[] x)
    {
        foreach (var st in _stages)
        {
            var y = new double[x.Length];
            double s1 = st.S1, s2 = st.S2;
            for (var i = 0; i < x.Length; i++)
            {
                var v = x[i];
                var o = st.B0 * v + s1;
                s1 = st.B1 * v - st.A1 * o + s2;
                s2 = st.B2 * v - st.A2 * o;
                y[i] = o;
            }
            st.S1 = s1;
            st.S2 = s2;
            x = y;
        }
        return x;
    }

    private double[] DeclickChunk(double[] x)
    {
        var y = new double[x.Length];
        for (var i = 0; i < x.Length; i++)
        {
            var v = x[i];
            var center = _dcPrev1;
            var d2 = center - 0.5 * (_dcPrev2 + v);
            var threshold = Math.Max(0.03, 6.0 * 1.4826 * _dcEma);
            if (Math.Abs(d2) > threshold)
            {
                y[i] = 0.5 * (_dcPrev2 + v);
            }
            else
            {
                y[i] = center;
                _dcEma = _dcEma * 0.98 + Math.Abs(d2) * 0.02;
            }
            _dcPrev2 = center;
            _dcPrev1 = v;
        }
        return y;
    }

    private double[] AgcChunk(double[] x)
    {
        var y = new double[x.Length];
        for (var i = 0; i < x.Length; i++)
        {
            var v = x[i];
            var frac = (_agcPos + 0.5) / AgcBlock;
            var gain = _agcFrom + (_agcTo - _agcFrom) * frac;
            y[i] = v * gain;
            _agcSum += v * v;
            _agcPos++;
            if (_agcPos >= AgcBlock)
            {
                var rms = Math.Sqrt(_agcSum / AgcBlock);
                var desired = _agcTarget / Math.Max(rms, 1e-9);
                desired = Math.Max(0.05, Math.Min(50.0, desired));
                var coef = desired < _agcTo ? AgcAttack : AgcRelease;
                var newGain = coef * _agcTo + (1.0 - coef) * desired;
                _agcFrom = _agcTo;
                _agcTo = newGain;
                _agcPos = 0;
                _agcSum = 0.0;
            }
        }
        return y;
    }

    private static void FftInverse(double[] re, double[] im)
    {
        var n = re.Length;
        for (var i = 0; i < n; i++) im[i] = -im[i];
        Fft.Transform(re, im);
        var inv = 1.0 / n;
        for (var i = 0; i < n; i++)
        {
            re[i] *= inv;
            im[i] = -im[i] * inv;
        }
    }

    private void UpdateNoiseProfile()
    {
        var n = _ringCount;
        var energies = new double[n];
        var maxEnergy = 0.0;
        for (var i = 0; i < n; i++)
        {
            energies[i] = _ringEnergies[i];
            if (energies[i] > maxEnergy) maxEnergy = energies[i];
        }
        var active = new List<int>();
        if (maxEnergy <= 1e-12)
        {
            for (var i = 0; i < n; i++) active.Add(i);
        }
        else
        {
            var threshold = Math.Max(1e-12, maxEnergy * 1e-10);
            for (var i = 0; i < n; i++) if (energies[i] > threshold) active.Add(i);
            if (active.Count == 0) for (var i = 0; i < n; i++) active.Add(i);
        }
        var nActive = active.Count;
        var count = nActive >= 8 ? Math.Max(3, (int)Math.Ceiling(nActive * 0.25)) : Math.Max(1, nActive / 5);
        count = Math.Max(1, Math.Min(count, nActive));
        active.Sort((a, b) =>
        {
            var c = energies[a].CompareTo(energies[b]);
            return c != 0 ? c : a.CompareTo(b);
        });
        var profile = new double[_bins];
        var vals = new double[count];
        for (var b = 0; b < _bins; b++)
        {
            for (var i = 0; i < count; i++) vals[i] = _ringMags[active[i]][b];
            Array.Sort(vals);
            var mid = count / 2;
            profile[b] = count % 2 == 1 ? vals[mid] : 0.5 * (vals[mid - 1] + vals[mid]);
        }
        _noiseProfile = profile;
        _profileAge = 0;
    }

    private double[] GateChunk(double[] x)
    {
        var outs = new List<double>();
        for (var i = 0; i < x.Length; i++)
        {
            _pending.Add(x[i]);
            while (_pending.Count >= _hop)
            {
                Array.Copy(_inHist, _hop, _inHist, 0, _nperseg - _hop);
                for (var j = 0; j < _hop; j++) _inHist[_nperseg - _hop + j] = _pending[j];
                _pending.RemoveRange(0, _hop);

                var re = new double[_nperseg];
                var im = new double[_nperseg];
                for (var k = 0; k < _nperseg; k++) re[k] = _inHist[k] * _window[k];
                Fft.Transform(re, im);
                var mag = new double[_bins];
                var energy = 0.0;
                for (var k = 0; k < _bins; k++)
                {
                    mag[k] = Math.Sqrt(re[k] * re[k] + im[k] * im[k]);
                    if (k >= 2) energy += mag[k] * mag[k];
                }
                var pos = _ringPos;
                Array.Copy(mag, _ringMags[pos], _bins);
                _ringEnergies[pos] = energy;
                _ringPos = (pos + 1) % RingFrames;
                _ringCount = Math.Min(RingFrames, _ringCount + 1);
                _profileAge++;
                if (_ringCount >= 4 && (_noiseProfile == null || _profileAge >= ProfileUpdateFrames))
                    UpdateNoiseProfile();

                var raw = new double[_bins];
                var noise = _noiseProfile;
                for (var k = 0; k < _bins; k++)
                {
                    var mg = mag[k];
                    var threshold = noise != null ? _alpha * noise[k] : 0.0;
                    raw[k] = Math.Min(1.0, Math.Max(0.0, (mg - threshold) / Math.Max(mg, 1e-12)));
                }
                var smooth = new double[_bins];
                for (var k = 0; k < _bins; k++)
                {
                    var prevSum = 0.0;
                    var curSum = 0.0;
                    for (var d = -1; d <= 1; d++)
                    {
                        var kk = Math.Max(0, Math.Min(_bins - 1, k + d));
                        prevSum += _prevRaw[kk];
                        curSum += raw[kk];
                    }
                    smooth[k] = Math.Max(_floor, Math.Min(1.0, (prevSum + 2.0 * curSum) / 9.0));
                }
                Array.Copy(raw, _prevRaw, _bins);

                var yRe = new double[_nperseg];
                var yIm = new double[_nperseg];
                for (var k = 0; k < _bins; k++)
                {
                    var g = smooth[k];
                    yRe[k] = re[k] * g;
                    yIm[k] = im[k] * g;
                    if (k != 0 && k != _nperseg / 2)
                    {
                        yRe[_nperseg - k] = yRe[k];
                        yIm[_nperseg - k] = -yIm[k];
                    }
                }
                FftInverse(yRe, yIm);
                for (var k = 0; k < _nperseg; k++) _ola[k] += yRe[k] * _window[k];
                for (var k = 0; k < _hop; k++) outs.Add(_ola[k] / _norm[k]);
                Array.Copy(_ola, _hop, _ola, 0, _nperseg - _hop);
                Array.Clear(_ola, _nperseg - _hop, _hop);
            }
        }
        return outs.ToArray();
    }

    public byte[] ProcessPcm16(byte[] pcm)
    {
        if (_mode == "off" || (_mode == "custom" && _customBypass) || pcm.Length < 2) return pcm;
        if (_mode == "custom" && _stages.Count == 0 && !_declickOn && !_gate && !_agcOn) return pcm;
        var usable = pcm.Length - (pcm.Length % 2);
        var n = usable / 2;
        var x = new double[n];
        for (var i = 0; i < n; i++)
        {
            var s = (short)(pcm[2 * i] | (pcm[2 * i + 1] << 8));
            x[i] = s / 32768.0;
        }
        if (_mode == "custom" && _declickOn) x = DeclickChunk(x);
        x = RunBiquads(x);
        if (_gate)
        {
            x = GateChunk(x);
            if (x.Length == 0) return Array.Empty<byte>();
        }
        if (_mode == "custom" && _agcOn) x = AgcChunk(x);
        var span = LimiterCeil - LimiterKnee;
        var outBytes = new byte[x.Length * 2];
        for (var i = 0; i < x.Length; i++)
        {
            var v = x[i];
            var a = Math.Abs(v);
            if (a > LimiterKnee)
            {
                var comp = LimiterKnee + span * Math.Tanh((a - LimiterKnee) / span);
                v = v < 0 ? -comp : comp;
            }
            v = Math.Max(-0.999969, Math.Min(0.999969, v));
            var s = (short)Math.Round(v * 32767.0);
            outBytes[2 * i] = (byte)(s & 0xff);
            outBytes[2 * i + 1] = (byte)((s >> 8) & 0xff);
        }
        return outBytes;
    }
}
