// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;

namespace SdrScan.Wpf;

/// <summary>JSON-persisted audio filter settings for the recording analysis tab.</summary>
public sealed class AudioFilterSettings
{
    public bool Bypass { get; set; }
    public string Preset { get; set; } = "custom";
    public double HighpassHz { get; set; } = 120.0;
    public double LowpassHz { get; set; } = 3700.0;
    public bool Notch50 { get; set; }
    public bool Notch60 { get; set; }
    public bool ToneNotch { get; set; }
    public double ToneNotchHz { get; set; } = 3200.0;
    public double ToneNotchQ { get; set; } = 30.0;
    public bool Denoise { get; set; } = true;
    public double DenoiseStrength { get; set; } = 0.6;
    public bool Agc { get; set; }
    public double AgcTargetDb { get; set; } = -16.0;
    public bool Normalize { get; set; } = true;
    public bool Declick { get; set; }

    public const int EqBands = 10;

    public double[] Eq { get; set; } = new double[EqBands];

    public AudioFilterSettings Clone()
    {
        var copy = (AudioFilterSettings)MemberwiseClone();
        copy.Eq = (double[])(Eq ?? Array.Empty<double>()).Clone();
        return copy;
    }

    /// <summary>True for the first defaults (wide 20 Hz, no gate/normalize) saved by older builds.</summary>
    public bool IsLegacyDefaultFilter()
    {
        if (Bypass || Preset != "wide") return false;
        if (Math.Abs(HighpassHz - 20.0) > 0.01 || Math.Abs(LowpassHz) > 0.01) return false;
        if (Notch50 || Notch60 || ToneNotch || Denoise || Agc || Normalize || Declick) return false;
        if (Math.Abs(DenoiseStrength - 0.6) > 0.01) return false;
        if (Eq == null || Eq.Length != EqBands) return false;
        foreach (var gain in Eq) if (Math.Abs(gain) > 0.01) return false;
        return true;
    }

    /// <summary>Clamp every value to a sane range and fill a 10-band EQ array.</summary>
    public AudioFilterSettings Sanitized()
    {
        var s = Clone();
        if (!AudioFilter.PresetKeys.Contains(s.Preset ?? "")) s.Preset = "custom";
        s.Preset ??= "custom";
        s.HighpassHz = AudioFilter.ClampFinite(s.HighpassHz, 0.0, 20000.0, 120.0);
        s.LowpassHz = AudioFilter.ClampFinite(s.LowpassHz, 0.0, 22000.0, 3700.0);
        s.ToneNotchHz = AudioFilter.ClampFinite(s.ToneNotchHz, 10.0, 22000.0, 3200.0);
        s.ToneNotchQ = AudioFilter.ClampFinite(s.ToneNotchQ, 1.0, 200.0, 30.0);
        s.DenoiseStrength = AudioFilter.ClampFinite(s.DenoiseStrength, 0.0, 1.0, 0.6);
        s.AgcTargetDb = AudioFilter.ClampFinite(s.AgcTargetDb, -40.0, -3.0, -16.0);
        var eq = new double[EqBands];
        if (s.Eq != null)
            for (var i = 0; i < Math.Min(eq.Length, s.Eq.Length); i++)
                eq[i] = AudioFilter.ClampFinite(s.Eq[i], -12.0, 12.0, 0.0);
        s.Eq = eq;
        return s;
    }
}

public sealed class FilterMetrics
{
    public bool Active { get; set; }
    public int Clicks { get; set; }
    public int Limited { get; set; }
    public int ClippedOut { get; set; }
    public int ClipIn { get; set; }
    public double PeakInDb { get; set; }
    public double RmsInDb { get; set; }
    public double PeakOutDb { get; set; }
    public double RmsOutDb { get; set; }
}

/// <summary>
/// Offline playback filters for WAV analysis. Mirrors
/// client/linux/sdrscan_gtk/audio_filter.py and the Android AudioFilter.kt.
/// </summary>
public static class AudioFilter
{
    public const double EqMaxDb = 12.0;
    public const double NormalizePeak = 0.891; // -1 dBFS
    public const double AgcMinGain = 0.05;
    public const double AgcMaxGain = 50.0;
    private const double LimiterKnee = 0.75;
    private const double LimiterCeil = 0.95;
    private const double NotchQMains = 20.0;
    private const double EqQ = 1.41;
    private const double DeclickMinThreshold = 0.03;
    private static readonly double[] ButterQ = { 0.541196100146197, 1.306562964876377 };

    public static readonly double[] EqFreqs =
        { 31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0 };
    public static readonly string[] EqLabels =
        { "31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k" };

    /// <summary>key, label, high-pass Hz, low-pass Hz (NaN = custom).</summary>
    public static readonly (string Key, string Label, double Hp, double Lp)[] Presets =
    {
        ("wide", "Широкий (20 Гц…)", 20.0, 0.0),
        ("voice", "Голос / рація (300–3400 Гц)", 300.0, 3400.0),
        ("air", "Авіа / AM (150–3500 Гц)", 150.0, 3500.0),
        ("fm", "FM-мовлення (30–15000 Гц)", 30.0, 15000.0),
        ("custom", "Власний", double.NaN, double.NaN),
    };

    public static readonly string[] PresetKeys =
        { "wide", "voice", "air", "fm", "custom" };

    public static double ClampFinite(double value, double lo, double hi, double fallback)
    {
        if (double.IsNaN(value) || double.IsInfinity(value)) value = fallback;
        return Math.Max(lo, Math.Min(hi, value));
    }

    public static bool TryPresetBand(string? preset, out double hp, out double lp)
    {
        foreach (var p in Presets)
        {
            if (p.Key != preset) continue;
            hp = p.Hp;
            lp = p.Lp;
            return !double.IsNaN(p.Hp);
        }
        hp = 120.0;
        lp = 3700.0;
        return false;
    }

    /* ------------------------------------------------------------- biquads */

    private readonly record struct Stage(char Kind, double F0, double Q, double GainDb);

    internal static (double b0, double b1, double b2, double a1, double a2) Coeffs(
        char kind, double f0, double sr, double q, double gainDb)
    {
        var w0 = 2.0 * Math.PI * f0 / sr;
        var cosw = Math.Cos(w0);
        var sinw = Math.Sin(w0);
        double b0, b1, b2, a0, a1, a2;
        if (kind == 'h') // high-pass
        {
            var alpha = sinw / (2.0 * q);
            b0 = (1.0 + cosw) * 0.5;
            b1 = -(1.0 + cosw);
            b2 = (1.0 + cosw) * 0.5;
            a0 = 1.0 + alpha;
            a1 = -2.0 * cosw;
            a2 = 1.0 - alpha;
        }
        else if (kind == 'l') // low-pass
        {
            var alpha = sinw / (2.0 * q);
            b0 = (1.0 - cosw) * 0.5;
            b1 = 1.0 - cosw;
            b2 = (1.0 - cosw) * 0.5;
            a0 = 1.0 + alpha;
            a1 = -2.0 * cosw;
            a2 = 1.0 - alpha;
        }
        else if (kind == 'n') // notch
        {
            var alpha = sinw / (2.0 * q);
            b0 = 1.0;
            b1 = -2.0 * cosw;
            b2 = 1.0;
            a0 = 1.0 + alpha;
            a1 = -2.0 * cosw;
            a2 = 1.0 - alpha;
        }
        else // peaking EQ
        {
            var a = Math.Pow(10.0, gainDb / 40.0);
            var alpha = sinw / (2.0 * EqQ);
            b0 = 1.0 + alpha * a;
            b1 = -2.0 * cosw;
            b2 = 1.0 - alpha * a;
            a0 = 1.0 + alpha / a;
            a1 = -2.0 * cosw;
            a2 = 1.0 - alpha / a;
        }
        return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0);
    }

    private static double[] ApplyBiquad(double[] x, (double b0, double b1, double b2, double a1, double a2) c)
    {
        var y = new double[x.Length];
        double s1 = 0, s2 = 0;
        for (var i = 0; i < x.Length; i++)
        {
            var v = x[i];
            var o = c.b0 * v + s1;
            s1 = c.b1 * v - c.a1 * o + s2;
            s2 = c.b2 * v - c.a2 * o;
            y[i] = o;
        }
        return y;
    }

    private static List<Stage> FilterStages(AudioFilterSettings s, int sr)
    {
        var stages = new List<Stage>();
        double limit = sr * 0.49;
        double hp = s.HighpassHz;
        if (hp > 0.0 && hp < limit)
            foreach (var q in ButterQ) stages.Add(new Stage('h', hp, q, 0));
        double lp = s.LowpassHz;
        if (lp > 0.0 && lp < limit)
            foreach (var q in ButterQ) stages.Add(new Stage('l', lp, q, 0));
        if (s.Notch50)
            for (var h = 1; h <= 4; h++)
            {
                var f = 50.0 * h;
                if (f < limit)
                {
                    stages.Add(new Stage('n', f, NotchQMains, 0));
                    stages.Add(new Stage('n', f, NotchQMains, 0));
                }
            }
        if (s.Notch60)
            for (var h = 1; h <= 4; h++)
            {
                var f = 60.0 * h;
                if (f < limit)
                {
                    stages.Add(new Stage('n', f, NotchQMains, 0));
                    stages.Add(new Stage('n', f, NotchQMains, 0));
                }
            }
        if (s.ToneNotch && s.ToneNotchHz >= 10.0 && s.ToneNotchHz < limit)
        {
            var q = Math.Max(1.0, Math.Min(200.0, s.ToneNotchQ));
            stages.Add(new Stage('n', s.ToneNotchHz, q, 0));
            stages.Add(new Stage('n', s.ToneNotchHz, q, 0));
        }
        for (var i = 0; i < EqFreqs.Length && i < s.Eq.Length; i++)
        {
            var g = s.Eq[i];
            if (Math.Abs(g) >= 0.05 && EqFreqs[i] < limit)
                stages.Add(new Stage('p', EqFreqs[i], EqQ, g));
        }
        return stages;
    }

    /* ------------------------------------------------------------- declick */

    private static double DeclickThreshold(double[] x)
    {
        var n = x.Length;
        if (n < 3) return DeclickMinThreshold;
        var d2 = new double[n - 2];
        for (var i = 1; i < n - 1; i++)
            d2[i - 1] = Math.Abs(x[i] - 0.5 * (x[i - 1] + x[i + 1]));
        return Math.Max(DeclickMinThreshold, 6.0 * 1.4826 * Median(d2));
    }

    public static double Median(double[] values)
    {
        if (values.Length == 0) return 0.0;
        var copy = (double[])values.Clone();
        Array.Sort(copy);
        var mid = copy.Length / 2;
        return copy.Length % 2 == 1 ? copy[mid] : 0.5 * (copy[mid - 1] + copy[mid]);
    }

    private static double[] Declick(double[] x, out int runs)
    {
        runs = 0;
        var n = x.Length;
        if (n < 5) return (double[])x.Clone();
        var threshold = DeclickThreshold(x);
        var marks = new bool[n];
        var any = false;
        for (var i = 1; i < n - 1; i++)
        {
            if (Math.Abs(x[i] - 0.5 * (x[i - 1] + x[i + 1])) > threshold)
            {
                marks[i] = true;
                any = true;
            }
        }
        if (!any) return (double[])x.Clone();
        var dil = (bool[])marks.Clone();
        for (var i = 0; i < n; i++)
        {
            if (!marks[i]) continue;
            if (i > 0) dil[i - 1] = true;
            if (i + 1 < n) dil[i + 1] = true;
        }
        var y = (double[])x.Clone();
        var k = 0;
        while (k < n)
        {
            if (!dil[k]) { k++; continue; }
            var a = k;
            while (k + 1 < n && dil[k + 1]) k++;
            var b = k;
            runs++;
            var left = a - 1;
            var right = b + 1;
            if (left >= 0 && right < n)
            {
                var xl = y[left];
                var xr = y[right];
                for (var j = a; j <= b; j++)
                    y[j] = xl + (xr - xl) * (j - left) / (double)(right - left);
            }
            else if (left >= 0)
                for (var j = a; j <= b; j++) y[j] = y[left];
            else if (right < n)
                for (var j = a; j <= b; j++) y[j] = y[right];
            else
                for (var j = a; j <= b; j++) y[j] = 0.0;
            k++;
        }
        return y;
    }

    /* ----------------------------------------------------------------- STFT */

    public static (int Nperseg, int Hop) StftParams(int sr)
    {
        var target = (int)Math.Round(sr * 0.032);
        var nperseg = 128;
        while (nperseg < target && nperseg < 1024) nperseg *= 2;
        nperseg = Math.Max(128, Math.Min(1024, nperseg));
        return (nperseg, Math.Max(1, nperseg / 4));
    }

    internal static double[] Hann(int n)
    {
        var w = new double[n];
        var denom = Math.Max(1, n - 1);
        for (var i = 0; i < n; i++)
            w[i] = 0.5 - 0.5 * Math.Cos(2.0 * Math.PI * i / denom);
        return w;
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

    private static (double[][] Mags, int Nperseg, int Hop) StftMagnitudes(double[] x, int sr)
    {
        var (nperseg, hop) = StftParams(sr);
        var window = Hann(nperseg);
        var pad = nperseg / 2;
        var padded = new double[pad + x.Length + pad];
        Array.Copy(x, 0, padded, pad, x.Length);
        var total = Math.Max(nperseg, padded.Length);
        var nframes = 1 + (total - nperseg) / hop;
        var bins = nperseg / 2 + 1;
        var mags = new double[nframes][];
        var re = new double[nperseg];
        var im = new double[nperseg];
        for (var m = 0; m < nframes; m++)
        {
            var start = m * hop;
            for (var i = 0; i < nperseg; i++)
            {
                var idx = start + i;
                re[i] = idx < padded.Length ? padded[idx] * window[i] : 0.0;
                im[i] = 0.0;
            }
            Fft.Transform(re, im);
            var row = new double[bins];
            for (var k = 0; k < bins; k++) row[k] = Math.Sqrt(re[k] * re[k] + im[k] * im[k]);
            mags[m] = row;
        }
        return (mags, nperseg, hop);
    }

    private static double[] FrameEnergies(double[][] mags)
    {
        var e = new double[mags.Length];
        for (var m = 0; m < mags.Length; m++)
        {
            double sum = 0;
            var row = mags[m];
            // skip DC and Hann leakage bins: constant offset/silence must not become the noise profile
            for (var k = 2; k < row.Length; k++) sum += row[k] * row[k];
            e[m] = sum;
        }
        return e;
    }

    private static double[] MedianPerBin(double[][] mags, IReadOnlyList<int> frames, int bins)
    {
        var profile = new double[bins];
        var vals = new double[Math.Max(1, frames.Count)];
        for (var b = 0; b < bins; b++)
        {
            for (var i = 0; i < frames.Count; i++) vals[i] = mags[frames[i]][b];
            var slice = frames.Count == vals.Length ? vals : vals[..frames.Count];
            profile[b] = Median(slice);
        }
        return profile;
    }

    private static List<int> ActiveNoiseFrames(double[] energies)
    {
        var n = energies.Length;
        var all = new List<int>(n);
        var maxEnergy = 0.0;
        foreach (var e in energies) if (e > maxEnergy) maxEnergy = e;
        if (maxEnergy <= 1e-12)
        {
            for (var i = 0; i < n; i++) all.Add(i);
            return all;
        }
        var threshold = Math.Max(1e-12, maxEnergy * 1e-10);
        for (var i = 0; i < n; i++) if (energies[i] > threshold) all.Add(i);
        if (all.Count == 0) for (var i = 0; i < n; i++) all.Add(i);
        return all;
    }

    public static double[] EstimateNoiseProfile(double[][] mags, int nperseg)
    {
        var nframes = mags.Length;
        var bins = nperseg / 2 + 1;
        if (nframes <= 0) return new double[bins];
        var energies = FrameEnergies(mags);
        var active = ActiveNoiseFrames(energies);
        var order = active.ToArray();
        Array.Sort(order, (a, b) =>
        {
            var c = energies[a].CompareTo(energies[b]);
            return c != 0 ? c : a.CompareTo(b);
        });
        var nActive = order.Length;
        var count = nActive >= 8 ? Math.Max(3, (int)Math.Ceiling(nActive * 0.25)) : Math.Max(1, nActive / 5);
        count = Math.Max(1, Math.Min(count, nActive));
        var quiet = order[..count];
        return MedianPerBin(mags, quiet, bins);
    }

    public static double[] CaptureNoiseProfile(short[] pcm, int sr, double? startSec = null, double? endSec = null)
    {
        var x = ToFloat(pcm);
        var (mags, nperseg, hop) = StftMagnitudes(x, sr);
        var nframes = mags.Length;
        var bins = nperseg / 2 + 1;
        if (nframes == 0) return new double[bins];
        var hasRange = startSec.HasValue && endSec.HasValue &&
                       !double.IsNaN(startSec.Value) && !double.IsNaN(endSec.Value) &&
                       !double.IsInfinity(startSec.Value) && !double.IsInfinity(endSec.Value) &&
                       endSec.Value - startSec.Value > 0.01;
        if (!hasRange) return EstimateNoiseProfile(mags, nperseg);
        var lo = (long)Math.Floor(Math.Max(0.0, startSec!.Value) * sr);
        var hi = (long)Math.Ceiling(endSec!.Value * sr);
        var frames = new List<int>();
        for (var m = 0; m < nframes; m++)
        {
            var center = (long)m * hop;
            if (center >= lo && center <= hi) frames.Add(m);
        }
        if (frames.Count == 0)
        {
            var near = (int)Math.Round(Math.Max(0.0, startSec.Value) * sr / hop);
            frames.Add(Math.Max(0, Math.Min(nframes - 1, near)));
        }
        var energies = FrameEnergies(mags);
        var maxEnergy = 0.0;
        foreach (var e in energies) if (e > maxEnergy) maxEnergy = e;
        if (maxEnergy > 1e-12)
        {
            var threshold = Math.Max(1e-12, maxEnergy * 1e-10);
            var activeSelected = new List<int>();
            foreach (var m in frames) if (energies[m] > threshold) activeSelected.Add(m);
            if (activeSelected.Count > 0) frames = activeSelected;
        }
        return MedianPerBin(mags, frames, bins);
    }

    private static double[] Denoise(double[] x, int sr, double strength, double[]? noiseProfile)
    {
        var (nperseg, hop) = StftParams(sr);
        var window = Hann(nperseg);
        var bins = nperseg / 2 + 1;
        var s = Math.Max(0.0, Math.Min(1.0, strength));
        var alpha = 1.0 + 2.0 * s;
        var floor = Math.Max(0.02, 0.12 - 0.10 * s);

        var pad = nperseg / 2;
        var padded = new double[pad + x.Length + pad + nperseg];
        Array.Copy(x, 0, padded, pad, x.Length);
        var total = Math.Max(nperseg, pad + x.Length + pad);
        var nframes = 1 + (total - nperseg) / hop;
        var specRe = new double[nframes][];
        var specIm = new double[nframes][];
        var mags = new double[nframes][];
        var re = new double[nperseg];
        var im = new double[nperseg];
        for (var m = 0; m < nframes; m++)
        {
            var start = m * hop;
            for (var i = 0; i < nperseg; i++)
            {
                var idx = start + i;
                re[i] = idx < padded.Length ? padded[idx] * window[i] : 0.0;
                im[i] = 0.0;
            }
            Fft.Transform(re, im);
            var rowRe = new double[bins];
            var rowIm = new double[bins];
            var rowMag = new double[bins];
            for (var k = 0; k < bins; k++)
            {
                rowRe[k] = re[k];
                rowIm[k] = im[k];
                rowMag[k] = Math.Sqrt(re[k] * re[k] + im[k] * im[k]);
            }
            specRe[m] = rowRe;
            specIm[m] = rowIm;
            mags[m] = rowMag;
        }
        double[] noiseMag;
        if (noiseProfile != null && noiseProfile.Length == bins) noiseMag = noiseProfile;
        else noiseMag = EstimateNoiseProfile(mags, nperseg);

        // raw gains
        var gains = new double[nframes][];
        for (var m = 0; m < nframes; m++)
        {
            var row = new double[bins];
            var magRow = mags[m];
            for (var k = 0; k < bins; k++)
            {
                var mg = magRow[k];
                var g = Math.Max(0.0, (mg - alpha * noiseMag[k]) / Math.Max(mg, 1e-12));
                row[k] = Math.Min(1.0, g);
            }
            gains[m] = row;
        }
        // smooth 3x3 and resynthesise
        var outBuf = new double[padded.Length];
        var wsum = new double[padded.Length];
        var fullRe = new double[nperseg];
        var fullIm = new double[nperseg];
        for (var m = 0; m < nframes; m++)
        {
            for (var k = 0; k < bins; k++)
            {
                double sum = 0;
                for (var dy = -1; dy <= 1; dy++)
                {
                    var mm = Math.Max(0, Math.Min(nframes - 1, m + dy));
                    var grow = gains[mm];
                    for (var dx = -1; dx <= 1; dx++)
                    {
                        var kk = Math.Max(0, Math.Min(bins - 1, k + dx));
                        sum += grow[kk];
                    }
                }
                var g = Math.Max(floor, Math.Min(1.0, sum / 9.0));
                fullRe[k] = specRe[m][k] * g;
                fullIm[k] = specIm[m][k] * g;
                if (k != 0 && k != nperseg / 2)
                {
                    fullRe[nperseg - k] = fullRe[k];
                    fullIm[nperseg - k] = -fullIm[k];
                }
            }
            FftInverse(fullRe, fullIm);
            var start = m * hop;
            for (var i = 0; i < nperseg; i++)
            {
                var idx = start + i;
                if (idx >= outBuf.Length) break;
                outBuf[idx] += fullRe[i] * window[i];
                wsum[idx] += window[i] * window[i];
            }
        }
        var y = new double[x.Length];
        for (var i = 0; i < x.Length; i++)
        {
            var idx = pad + i;
            y[i] = outBuf[idx] / Math.Max(wsum[idx], 1e-9);
        }
        return y;
    }

    /* ------------------------------------------------------------------ AGC */

    private static double[] Agc(double[] x, int sr, double targetDb, out int limited)
    {
        limited = 0;
        var n = x.Length;
        if (n == 0) return x;
        var target = Math.Pow(10.0, targetDb / 20.0);
        var block = Math.Max(1, (int)Math.Round(sr * 0.02));
        var nb = (n + block - 1) / block;
        var desired = new double[nb];
        for (var b = 0; b < nb; b++)
        {
            var a = b * block;
            var e = Math.Min(n, a + block);
            double sum = 0;
            for (var i = a; i < e; i++) sum += x[i] * x[i];
            var rms = e > a ? Math.Sqrt(sum / (e - a)) : 0.0;
            var g = target / Math.Max(rms, 1e-9);
            desired[b] = Math.Max(AgcMinGain, Math.Min(AgcMaxGain, g));
        }
        var gains = new double[nb];
        var cur = desired[0];
        var dt = block / (double)sr;
        var attack = Math.Exp(-dt / 0.02);
        var release = Math.Exp(-dt / 0.25);
        for (var b = 0; b < nb; b++)
        {
            var coef = desired[b] < cur ? attack : release;
            cur = coef * cur + (1.0 - coef) * desired[b];
            gains[b] = cur;
        }
        var y = new double[n];
        var span = LimiterCeil - LimiterKnee;
        for (var i = 0; i < n; i++)
        {
            var pos = i / (double)block - 0.5;
            var b0 = (int)Math.Floor(pos);
            var frac = pos - b0;
            var g0 = gains[Math.Max(0, Math.Min(nb - 1, b0))];
            var g1 = gains[Math.Max(0, Math.Min(nb - 1, b0 + 1))];
            var v = x[i] * (g0 + (g1 - g0) * frac);
            var a = Math.Abs(v);
            if (a > LimiterKnee)
            {
                limited++;
                var comp = LimiterKnee + span * Math.Tanh((a - LimiterKnee) / span);
                v = Math.CopySign(comp, v);
            }
            y[i] = v;
        }
        return y;
    }

    /* ------------------------------------------------------------- processing */

    private static double[] ToFloat(short[] pcm)
    {
        var x = new double[pcm.Length];
        for (var i = 0; i < pcm.Length; i++) x[i] = pcm[i] / 32768.0;
        return x;
    }

    private static short[] ToPcm(double[] x)
    {
        var pcm = new short[x.Length];
        for (var i = 0; i < x.Length; i++)
        {
            var v = Math.Max(-0.999969, Math.Min(0.999969, x[i]));
            pcm[i] = (short)Math.Round(v * 32767.0);
        }
        return pcm;
    }

    private static (double Peak, double Rms) Stats(double[] x)
    {
        if (x.Length == 0) return (0, 0);
        double peak = 0, sumSq = 0;
        foreach (var v in x)
        {
            var a = Math.Abs(v);
            if (a > peak) peak = a;
            sumSq += v * v;
        }
        return (peak, Math.Sqrt(sumSq / x.Length));
    }

    private static double ToDb(double linear) => 20.0 * Math.Log10(linear + 1e-9);

    public static double[] Process(double[] samples, int sr, AudioFilterSettings settings,
        double[]? noiseProfile, out FilterMetrics metrics)
    {
        var s = settings.Sanitized();
        var x = (double[])samples.Clone();
        var n = x.Length;
        var (inPeak, inRms) = Stats(x);
        metrics = new FilterMetrics
        {
            Active = false,
            PeakInDb = ToDb(inPeak),
            RmsInDb = ToDb(inRms),
            PeakOutDb = ToDb(inPeak),
            RmsOutDb = ToDb(inRms),
        };
        if (s.Bypass || n == 0) return x;

        metrics.Active = true;
        if (s.Declick)
        {
            x = Declick(x, out var clicks);
            metrics.Clicks = clicks;
        }
        double mean = 0;
        for (var i = 0; i < n; i++) mean += x[i];
        mean /= n;
        for (var i = 0; i < n; i++) x[i] -= mean;

        foreach (var st in FilterStages(s, sr))
            x = ApplyBiquad(x, Coeffs(st.Kind, st.F0, sr, st.Q, st.GainDb));

        if (s.Denoise)
            x = Denoise(x, sr, s.DenoiseStrength, noiseProfile);

        var limited = 0;
        if (s.Agc)
            x = Agc(x, sr, s.AgcTargetDb, out limited);
        metrics.Limited = limited;

        if (s.Normalize)
        {
            var peak = Stats(x).Peak;
            if (peak > 1e-9)
            {
                var scale = NormalizePeak / peak;
                for (var i = 0; i < x.Length; i++) x[i] *= scale;
            }
        }

        var (outPeak, outRms) = Stats(x);
        var clipped = 0;
        for (var i = 0; i < x.Length; i++)
        {
            if (Math.Abs(x[i]) <= 1.0) continue;
            clipped++;
            x[i] = Math.Max(-0.999969, Math.Min(0.999969, x[i]));
        }
        metrics.ClippedOut = clipped;
        metrics.PeakOutDb = ToDb(outPeak);
        metrics.RmsOutDb = ToDb(outRms);
        return x;
    }

    public static short[] ProcessPcm16(short[] pcm, int sr, AudioFilterSettings settings,
        double[]? noiseProfile, out FilterMetrics metrics)
    {
        var s = settings.Sanitized();
        var clipIn = 0;
        foreach (var v in pcm)
            if (v >= 32767 || v <= -32768) clipIn++;
        var x = ToFloat(pcm);
        var y = Process(x, sr, s, noiseProfile, out metrics);
        metrics.ClipIn = clipIn;
        return s.Bypass ? (short[])pcm.Clone() : ToPcm(y);
    }

    /* ------------------------------------------------- before/after spectrum */

    public static double[] ComputeAverageSpectrum(short[] pcm, int sr, int points = 256)
    {
        points = Math.Max(2, points);
        var x = ToFloat(pcm);
        var n = x.Length;
        var result = new double[points];
        if (n == 0)
        {
            Array.Fill(result, -120.0);
            return result;
        }
        var fftSize = 1024;
        if (n < fftSize)
        {
            fftSize = 32;
            while (fftSize < n && fftSize < 1024) fftSize *= 2;
        }
        var hop = Math.Max(1, fftSize / 2);
        var window = Hann(fftSize);
        double cg = 0;
        foreach (var v in window) cg += v;
        cg = Math.Max(1.0, cg);
        var bins = fftSize / 2 + 1;
        var power = new double[bins];
        var nframes = n > fftSize ? 1 + (n - fftSize + hop - 1) / hop : 1;
        var re = new double[fftSize];
        var im = new double[fftSize];
        for (var m = 0; m < nframes; m++)
        {
            var start = m * hop;
            for (var i = 0; i < fftSize; i++)
            {
                var idx = start + i;
                re[i] = idx < n ? x[idx] * window[i] : 0.0;
                im[i] = 0.0;
            }
            Fft.Transform(re, im);
            for (var k = 0; k < bins; k++)
            {
                var mag = Math.Sqrt(re[k] * re[k] + im[k] * im[k]) * (2.0 / cg);
                power[k] += mag * mag;
            }
        }
        for (var k = 0; k < bins; k++) power[k] /= Math.Max(1, nframes);
        for (var px = 0; px < points; px++)
        {
            var k0 = (int)Math.Floor(px * bins / (double)points);
            var k1 = (int)Math.Ceiling((px + 1) * bins / (double)points);
            k0 = Math.Min(bins - 1, Math.Max(0, k0));
            k1 = Math.Min(bins, Math.Max(k0 + 1, k1));
            double best = 0;
            for (var k = k0; k < k1; k++) if (power[k] > best) best = power[k];
            result[px] = 10.0 * Math.Log10(best + 1e-12);
        }
        return result;
    }
}
