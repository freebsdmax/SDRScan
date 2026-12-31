// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;

namespace SdrScan.Wpf;

internal sealed class LocalSpectrumResult
{
    public byte[] Raw { get; init; } = Array.Empty<byte>();
    public int Fft { get; init; }
    public double PeakDb { get; init; }
    public double PeakOffsetHz { get; init; }
}

/// <summary>
/// Offline IQ file processing inside the Windows client: reads cu8/cs16/cf32
/// raw files or stereo WAV I/Q and computes panorama frames, a whole-file
/// waterfall, demodulated 16 kHz PCM and a peak listing with no server needed.
/// </summary>
internal sealed class LocalIqFile : IDisposable
{
    public string Path { get; }
    public string Name => System.IO.Path.GetFileName(Path);
    public string Format { get; }
    public double SampleRate { get; }
    public double CenterFreq { get; }
    public long TotalSamples { get; }
    public double DurationS => SampleRate > 0 ? TotalSamples / SampleRate : 0.0;
    public long SizeBytes { get; }

    private readonly long _dataOffset;
    private readonly int _bytesPerIq;
    private readonly string _kind; // u8 | s16 | f32
    private readonly object _ioLock = new();
    private readonly object _digitalLock = new();
    private LocalDsdFme? _digital;
    private FileStream? _fs;
    private bool _disposed;

    public static bool IsDigitalMode(string mode) =>
        mode is "p25" or "dmr" or "nxdn" or "nxdn96";

    private LocalIqFile(string path, string format, string kind, double sampleRate,
        double centerFreq, long dataOffset, long totalSamples, int bytesPerIq, long sizeBytes)
    {
        Path = path;
        Format = format;
        _kind = kind;
        SampleRate = sampleRate;
        CenterFreq = centerFreq;
        _dataOffset = dataOffset;
        TotalSamples = totalSamples;
        _bytesPerIq = bytesPerIq;
        SizeBytes = sizeBytes;
        _fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
            1 << 20, FileOptions.RandomAccess);
    }

    public static LocalIqFile Open(string path, string format, double rateHz, double centerHz)
    {
        if (!File.Exists(path)) throw new FileNotFoundException("IQ-файл не знайдено", path);
        var size = new FileInfo(path).Length;
        if (size <= 0) throw new InvalidOperationException("порожній IQ-файл");
        var fmt = (format ?? "auto").Trim().ToLowerInvariant();
        if (fmt is "" or "auto")
        {
            fmt = System.IO.Path.GetExtension(path).ToLowerInvariant() switch
            {
                ".wav" => "wav_iq",
                ".cu8" or ".u8" => "cu8",
                ".cs16" or ".c16" => "cs16",
                ".cf32" or ".c32" => "cf32",
                _ => "cu8",
            };
        }
        if (fmt == "wav") fmt = "wav_iq";
        if (fmt is not ("cu8" or "cs16" or "cf32" or "wav_iq"))
            throw new InvalidOperationException($"невідомий формат IQ: {fmt}");

        var center = double.IsFinite(centerHz) && centerHz >= 0 ? centerHz : 0.0;
        if (fmt == "wav_iq")
        {
            var (kind, rate, dataOffset, dataBytes) = ProbeWav(path);
            var bpi = kind == "s16" ? 4 : 8;
            var samples = dataBytes / bpi;
            if (samples < 16) throw new InvalidOperationException("замало IQ-семплів для аналізу");
            return new LocalIqFile(path, "wav_iq", kind, rate, center, dataOffset,
                samples, bpi, size);
        }
        if (!double.IsFinite(rateHz) || rateHz < 8000 || rateHz > 100_000_000)
            throw new InvalidOperationException("частота дискретизації має бути 8 кГц…100 МГц");
        var (k2, bpi2) = fmt switch
        {
            "cu8" => ("u8", 2),
            "cs16" => ("s16", 4),
            _ => ("f32", 8),
        };
        var rawSamples = dataBytesFor(size, bpi2) / bpi2;
        if (rawSamples < 16) throw new InvalidOperationException("замало IQ-семплів для аналізу");
        return new LocalIqFile(path, fmt, k2, rateHz, center, 0, rawSamples, bpi2, size);
    }

    private static long dataBytesFor(long size, int bpi) => size - (size % bpi);

    private static (string kind, double rate, long dataOffset, long dataBytes) ProbeWav(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        var fileSize = fs.Length;
        var head = new byte[12];
        if (fs.Read(head, 0, 12) != 12 || Enc(head, 0) != "RIFF" || Enc(head, 8) != "WAVE")
            throw new InvalidOperationException("це не WAV-файл");
        int audioFormat = 0, channels = 0, rate = 0, bits = 0;
        long dataOffset = -1, dataSize = 0;
        var pos = 12L;
        var chunk = new byte[8];
        while (pos + 8 <= fileSize)
        {
            fs.Position = pos;
            if (fs.Read(chunk, 0, 8) != 8) break;
            var cid = Enc(chunk, 0);
            var csize = BitConverter.ToUInt32(chunk, 4);
            var payload = pos + 8;
            if (cid == "fmt ")
            {
                var body = new byte[(int)Math.Min(csize, 40u)];
                var got = fs.Read(body, 0, body.Length);
                if (got >= 16)
                {
                    audioFormat = body[0] | (body[1] << 8);
                    channels = body[2] | (body[3] << 8);
                    rate = (int)BitConverter.ToUInt32(body, 4);
                    bits = body[14] | (body[15] << 8);
                }
            }
            else if (cid == "data")
            {
                dataOffset = payload;
                dataSize = csize;
                if (csize == 0 || csize == 0xFFFFFFFF || payload + csize > fileSize)
                    dataSize = fileSize - payload;
                break;
            }
            if (csize == 0) break;
            pos = payload + csize + (csize & 1);
        }
        if (audioFormat == 0 || dataOffset < 0)
            throw new InvalidOperationException("у WAV немає секцій fmt/data");
        if (channels != 2)
            throw new InvalidOperationException("для IQ потрібен стерео WAV (2 канали I/Q)");
        if (rate < 8000 || rate > 100_000_000)
            throw new InvalidOperationException($"некоректна частота дискретизації WAV: {rate}");
        string kind;
        if (audioFormat == 1 && bits == 16) kind = "s16";
        else if (audioFormat == 3 && bits == 32) kind = "f32";
        else throw new InvalidOperationException("WAV IQ підтримує PCM16 або float32 stereo");
        var bpi = kind == "s16" ? 4 : 8;
        dataSize -= dataSize % bpi;
        return (kind, rate, dataOffset, dataSize);
    }

    private static string Enc(byte[] b, int o) => Encoding.ASCII.GetString(b, o, 4);

    private int ReadIq(long start, int count, out float[] re, out float[] im)
    {
        if (_disposed) throw new ObjectDisposedException(nameof(LocalIqFile));
        start = Math.Max(0, Math.Min(start, TotalSamples));
        count = (int)Math.Max(0, Math.Min(count, TotalSamples - start));
        if (count <= 0)
        {
            re = Array.Empty<float>();
            im = Array.Empty<float>();
            return 0;
        }
        var buf = new byte[checked(count * _bytesPerIq)];
        lock (_ioLock)
        {
            var fs = _fs ?? throw new ObjectDisposedException(nameof(LocalIqFile));
            fs.Position = _dataOffset + start * _bytesPerIq;
            var got = 0;
            while (got < buf.Length)
            {
                var n = fs.Read(buf, got, buf.Length - got);
                if (n <= 0) break;
                got += n;
            }
            count = got / _bytesPerIq;
        }
        re = new float[count];
        im = new float[count];
        if (_kind == "u8")
        {
            for (var i = 0; i < count; i++)
            {
                var o = i * 2;
                re[i] = (buf[o] - 127.5f) / 127.5f;
                im[i] = (buf[o + 1] - 127.5f) / 127.5f;
            }
        }
        else if (_kind == "s16")
        {
            for (var i = 0; i < count; i++)
            {
                var o = i * 4;
                var ri = (short)(buf[o] | (buf[o + 1] << 8));
                var qi = (short)(buf[o + 2] | (buf[o + 3] << 8));
                re[i] = ri / 32768f;
                im[i] = qi / 32768f;
            }
        }
        else
        {
            for (var i = 0; i < count; i++)
            {
                var o = i * 8;
                var ri = BitConverter.ToSingle(buf, o);
                var qi = BitConverter.ToSingle(buf, o + 4);
                re[i] = float.IsFinite(ri) ? ri : 0f;
                im[i] = float.IsFinite(qi) ? qi : 0f;
            }
        }
        return count;
    }

    private static int NextPow2(int n)
    {
        var p = 1;
        while (p < n) p <<= 1;
        return p;
    }

    private static int PowerOfTwoClamped(int value, int low, int high)
    {
        value = Math.Clamp(value, low, high);
        var exp = (int)Math.Round(Math.Log2(value));
        return 1 << Math.Clamp(exp, 0, 30);
    }

    private static double MedianCopy(double[] values)
    {
        if (values.Length == 0) return 0;
        var copy = (double[])values.Clone();
        Array.Sort(copy);
        return copy[copy.Length / 2];
    }

    private static double MedianCopy(float[] values)
    {
        if (values.Length == 0) return 0;
        var copy = (float[])values.Clone();
        Array.Sort(copy);
        return copy[copy.Length / 2];
    }

    private static double[] Hann(int n)
    {
        var w = new double[n];
        if (n <= 1) { if (n == 1) w[0] = 1; return w; }
        for (var i = 0; i < n; i++)
            w[i] = 0.5 - 0.5 * Math.Cos(2.0 * Math.PI * i / (n - 1));
        return w;
    }

    private static void AvgPowerFFT(float[] srcRe, float[] srcIm, int offset, int n,
        double[] window, double[] power)
    {
        var re = new double[n];
        var im = new double[n];
        for (var i = 0; i < n; i++)
        {
            var idx = offset + i;
            if (idx < srcRe.Length)
            {
                re[i] = srcRe[idx] * window[i];
                im[i] = srcIm[idx] * window[i];
            }
        }
        Fft.Transform(re, im);
        var half = n / 2;
        for (var k = 0; k < n; k++)
        {
            var j = k + half;
            if (j >= n) j -= n;
            power[j] += re[k] * re[k] + im[k] * im[k];
        }
    }

    private const int SpectrumSegments = 8;
    private const double LiveBlockSeconds = 0.068;
    private const int DefaultWaterfallAvg = 8;

    private static double[] RollingExtreme(double[] values, int window, bool findMin)
    {
        var n = values.Length;
        if (window <= 1) return (double[])values.Clone();
        var pad = window / 2;
        var padded = new double[n + 2 * pad];
        for (var i = 0; i < padded.Length; i++)
            padded[i] = values[Math.Clamp(i - pad, 0, n - 1)];
        var result = new double[n];
        var deque = new int[padded.Length];
        var head = 0;
        var tail = 0;
        for (var i = 0; i < padded.Length; i++)
        {
            while (head < tail && deque[head] <= i - window) head++;
            while (head < tail && (findMin
                       ? padded[deque[tail - 1]] >= padded[i]
                       : padded[deque[tail - 1]] <= padded[i]))
                tail--;
            deque[tail++] = i;
            if (i >= window - 1) result[i - window + 1] = padded[deque[head]];
        }
        return result;
    }

    private static double[] FlattenBaseline(double[] db)
    {
        var n = db.Length;
        if (n < 8) return (double[])db.Clone();
        var window = Math.Max(5, (n / 8) | 1);
        window = Math.Min(window, n % 2 == 1 ? n : n - 1);
        if (window < 3) return (double[])db.Clone();
        var low = RollingExtreme(db, window, findMin: true);
        return RollingExtreme(low, window, findMin: false);
    }

    private static void MakeRelativeDb(double[] db, bool flatten, double[] rel)
    {
        var n = db.Length;
        if (flatten)
        {
            var baseline = FlattenBaseline(db);
            for (var j = 0; j < n; j++) rel[j] = db[j] - baseline[j];
        }
        else
        {
            var noise = MedianCopy(db);
            for (var j = 0; j < n; j++) rel[j] = db[j] - noise;
        }
        var center = MedianCopy(rel);
        for (var j = 0; j < n; j++) rel[j] -= center;
    }

    private void LiveBlockParams(int n, out double sr, out int blockSamples, out int segments)
    {
        sr = SampleRate;
        blockSamples = Math.Max(1, (int)Math.Round(sr * LiveBlockSeconds));
        segments = blockSamples >= n
            ? Math.Min(SpectrumSegments, Math.Max(1, blockSamples / n))
            : 1;
    }

    private double[]? WelchPsd(long start, int n, int segments, double[] window,
        double coherentGain)
    {
        var total = checked(n * segments);
        var have = ReadIq(start, total, out var re, out var im);
        if (have <= 0) return null;
        var power = new double[n];
        var segRe = new double[n];
        var segIm = new double[n];
        var scale = 1.0 / (n * Math.Max(coherentGain, 1e-9));
        var half = n / 2;
        var invSeg = 1.0 / segments;
        for (var seg = 0; seg < segments; seg++)
        {
            var baseIdx = seg * n;
            for (var i = 0; i < n; i++)
            {
                var idx = baseIdx + i;
                if (idx < have)
                {
                    segRe[i] = re[idx] * window[i];
                    segIm[i] = im[idx] * window[i];
                }
                else
                {
                    segRe[i] = 0;
                    segIm[i] = 0;
                }
            }
            Fft.Transform(segRe, segIm);
            for (var k = 0; k < n; k++)
            {
                var ar = segRe[k] * scale;
                var ai = segIm[k] * scale;
                var j = k + half;
                if (j >= n) j -= n;
                power[j] += (ar * ar + ai * ai) * invSeg;
            }
        }
        return power;
    }

    public LocalSpectrumResult SpectrumFrame(double timeS, int fft,
        int avg = DefaultWaterfallAvg, bool flatten = false)
    {
        var n = PowerOfTwoClamped(fft, 128, 8192);
        LiveBlockParams(n, out var sr, out var blockSamples, out var segments);
        var window = Hann(n);
        var coherentGain = window.Length > 0 ? window.Average() : 0.5;
        avg = Math.Clamp(avg, 1, 16);
        var totalBlocks = Math.Max(1L, (long)Math.Ceiling(TotalSamples / (double)blockSamples));
        var frame = (long)Math.Floor(Math.Max(0.0, timeS) * sr / blockSamples);
        frame = Math.Clamp(frame, 0, totalBlocks - 1);
        var first = Math.Max(0, frame - avg + 1);
        var power = new double[n];
        var used = 0;
        for (var idx = first; idx <= frame; idx++)
        {
            var current = WelchPsd(idx * blockSamples, n, segments, window, coherentGain);
            if (current == null) continue;
            for (var j = 0; j < n; j++) power[j] += current[j];
            used++;
        }
        if (used == 0) throw new InvalidOperationException("файл не містить даних");
        var db = new double[n];
        var invUsed = 1.0 / used;
        for (var j = 0; j < n; j++) db[j] = 10.0 * Math.Log10(power[j] * invUsed + 1e-15);
        var rel = new double[n];
        MakeRelativeDb(db, flatten, rel);
        var raw = new byte[n];
        var maxRel = double.NegativeInfinity;
        var maxIdx = 0;
        for (var j = 0; j < n; j++)
        {
            var rv = rel[j];
            if (rv > maxRel) { maxRel = rv; maxIdx = j; }
            var scale = Math.Clamp((rv + 10.0) / 40.0, 0.0, 1.0);
            raw[j] = (byte)Math.Round(scale * 255.0);
        }
        return new LocalSpectrumResult
        {
            Raw = raw,
            Fft = n,
            PeakDb = maxRel,
            PeakOffsetHz = (maxIdx - n / 2.0 + 0.5) * sr / n,
        };
    }

    public byte[] WaterfallRows(int rows = 256, int fft = 1024,
        int avg = DefaultWaterfallAvg, bool flatten = false)
    {
        rows = Math.Clamp(rows, 16, 256);
        var n = PowerOfTwoClamped(fft, 256, 2048);
        LiveBlockParams(n, out var sr, out var blockSamples, out var segments);
        var window = Hann(n);
        var coherentGain = window.Length > 0 ? window.Average() : 0.5;
        avg = Math.Clamp(avg, 1, 16);
        var total = n * segments;
        var duration = TotalSamples / sr;
        var alpha = 1.0;
        if (avg > 1 && duration > 0)
        {
            var blockSec = blockSamples / sr;
            var tau = -blockSec / Math.Log(1.0 - 1.0 / avg);
            var rowDt = duration / rows;
            if (tau > 0 && rowDt > 0) alpha = 1.0 - Math.Exp(-rowDt / tau);
        }
        alpha = Math.Clamp(alpha, 0.0, 1.0);
        var maxStart = Math.Max(0, TotalSamples - total);
        var outBytes = new byte[rows * n];
        var ema = new double[n];
        var haveEma = false;
        var db = new double[n];
        var rel = new double[n];
        for (var r = 0; r < rows; r++)
        {
            var frac = (r + 0.5) / rows;
            var center = (long)(frac * TotalSamples);
            var start = TotalSamples < total ? 0 : Math.Clamp(center - total / 2, 0, maxStart);
            var current = WelchPsd(start, n, segments, window, coherentGain);
            if (!haveEma)
            {
                if (current == null) Array.Clear(ema, 0, ema.Length);
                else Array.Copy(current, ema, n);
                haveEma = true;
            }
            else if (current != null)
            {
                for (var j = 0; j < n; j++) ema[j] += (current[j] - ema[j]) * alpha;
            }
            for (var j = 0; j < n; j++) db[j] = 10.0 * Math.Log10(ema[j] + 1e-15);
            MakeRelativeDb(db, flatten, rel);
            var baseIdx = r * n;
            for (var j = 0; j < n; j++)
            {
                var scale = Math.Clamp((rel[j] + 10.0) / 40.0, 0.0, 1.0);
                outBytes[baseIdx + j] = (byte)Math.Round(scale * 255.0);
            }
        }
        return outBytes;
    }

    /* ------------------------------------------------------------------ */
    /* demodulation                                                        */
    /* ------------------------------------------------------------------ */
    private static void DecimateAvg(ref float[] re, ref float[] im, int factor)
    {
        while (factor > 1 && re.Length > 0)
        {
            var root = Math.Max(2, (int)Math.Round(Math.Sqrt(factor)));
            var div = 1;
            for (var d = Math.Min(root, factor); d > 1; d--)
                if (factor % d == 0) { div = d; break; }
            if (div <= 1) div = factor;
            var usable = (re.Length / div) * div;
            if (usable <= 0)
            {
                re = Array.Empty<float>();
                im = Array.Empty<float>();
                return;
            }
            var outLen = usable / div;
            var nr = new float[outLen];
            var ni = new float[outLen];
            var inv = 1f / div;
            for (var k = 0; k < outLen; k++)
            {
                float sr = 0, si = 0;
                var b = k * div;
                for (var j = 0; j < div; j++)
                {
                    sr += re[b + j];
                    si += im[b + j];
                }
                nr[k] = sr * inv;
                ni[k] = si * inv;
            }
            re = nr;
            im = ni;
            factor /= div;
        }
    }

    private static float[] FirLowpass(float[] x, double cutoffHz, double sr, int taps = 65)
    {
        if (x.Length < 8 || cutoffHz <= 0 || cutoffHz >= sr * 0.47)
            return (float[])x.Clone();
        var n = Math.Max(9, taps | 1);
        var half = (n - 1) / 2.0;
        var fc = cutoffHz / sr;
        var h = new double[n];
        double sum = 0;
        for (var i = 0; i < n; i++)
        {
            var m = i - half;
            var sinc = Math.Abs(m) < 1e-12 ? 1.0 : Math.Sin(2.0 * Math.PI * fc * m) / (2.0 * Math.PI * fc * m);
            h[i] = 2.0 * fc * sinc * (0.54 - 0.46 * Math.Cos(2.0 * Math.PI * i / (n - 1)));
            sum += h[i];
        }
        if (sum == 0) return (float[])x.Clone();
        for (var i = 0; i < n; i++) h[i] /= sum;
        var o = new float[x.Length];
        for (var i = 0; i < x.Length; i++)
        {
            double acc = 0;
            for (var m = 0; m < n; m++)
            {
                var idx = i + m - (n - 1) / 2;
                if ((uint)idx < (uint)x.Length) acc += x[idx] * h[m];
            }
            o[i] = (float)acc;
        }
        return o;
    }

    private static void FirComplex(ref float[] re, ref float[] im, double cutoffHz, double sr, int taps = 65)
    {
        re = FirLowpass(re, cutoffHz, sr, taps);
        im = FirLowpass(im, cutoffHz, sr, taps);
    }

    private static float[] Resample16k(float[] audio, double sr)
    {
        if (audio.Length == 0 || sr <= 0) return Array.Empty<float>();
        if (Math.Abs(sr - 16000.0) < 1.0) return (float[])audio.Clone();
        var outLen = Math.Max(1, (int)Math.Round(audio.Length * 16000.0 / sr));
        var filtered = sr > 18000
            ? FirLowpass(audio, Math.Min(7000.0, sr * 0.45), sr, 65)
            : audio;
        var result = new float[outLen];
        var step = sr / 16000.0;
        for (var i = 0; i < outLen; i++)
        {
            var pos = i * step;
            var i0 = (int)Math.Floor(pos);
            if (i0 >= filtered.Length - 1)
            {
                result[i] = filtered[^1];
                continue;
            }
            var f = pos - i0;
            result[i] = (float)(filtered[i0] * (1.0 - f) + filtered[i0 + 1] * f);
        }
        return result;
    }

    private static double DefaultBw(string mode) => mode switch
    {
        "am" => 9000.0,
        "wfm" => 200000.0,
        "usb" => 3000.0,
        "lsb" => 3000.0,
        "p25" => 12500.0,
        "dmr" => 12500.0,
        "nxdn" => 8000.0,
        "nxdn96" => 12500.0,
        _ => 12500.0,
    };

    public void StopDigital()
    {
        lock (_digitalLock)
        {
            try { _digital?.Dispose(); } catch { /* ignore */ }
            _digital = null;
        }
    }

    public byte[] DemodChunk(double startS, double durationS, double offsetHz,
        string mode, double bwHz)
    {
        mode = (mode ?? "nfm").ToLowerInvariant();
        if (IsDigitalMode(mode))
            return DemodDigitalChunk(startS, durationS, offsetHz, mode, bwHz);
        if (mode is not ("am" or "nfm" or "wfm" or "usb" or "lsb"))
            throw new InvalidOperationException($"режим {mode} не підтримується для IQ-плеєра");
        var duration = Math.Clamp(durationS, 0.05, 5.0);
        var sr = SampleRate;
        if (Math.Abs(offsetHz) > sr * 0.5)
            throw new InvalidOperationException("VFO поза смугою IQ-файлу");
        var bw = bwHz > 0 ? bwHz : DefaultBw(mode);
        bw = Math.Clamp(bw, 500.0, Math.Min(250000.0, sr * 0.95));
        var outSamples = (int)Math.Round(duration * 16000.0);
        if (outSamples <= 0) return Array.Empty<byte>();

        var startSample = (long)Math.Round(Math.Max(0.0, startS) * sr);
        var count = (int)Math.Min(Math.Round(duration * sr), TotalSamples - startSample);
        if (count < 16) return new byte[outSamples * 2];
        var got = ReadIq(startSample, count, out var re, out var im);
        if (got < 16) return new byte[outSamples * 2];

        // mixing by the VFO offset; absolute sample time keeps LO phase continuous
        var w = -2.0 * Math.PI * offsetHz / sr;
        var cw = Math.Cos(w);
        var sw = Math.Sin(w);
        var cosP = Math.Cos(w * startSample);
        var sinP = Math.Sin(w * startSample);
        for (var i = 0; i < got; i++)
        {
            var ri = re[i];
            var qi = im[i];
            re[i] = (float)(ri * cosP - qi * sinP);
            im[i] = (float)(ri * sinP + qi * cosP);
            var nc = cosP * cw - sinP * sw;
            var ns = sinP * cw + cosP * sw;
            cosP = nc;
            sinP = ns;
            if ((i & 4095) == 4095)
            {
                var ph = w * (startSample + i + 1);
                cosP = Math.Cos(ph);
                sinP = Math.Sin(ph);
            }
        }

        var decim = mode == "wfm"
            ? Math.Max(1, (int)Math.Round(sr / 240000.0))
            : Math.Max(1, (int)Math.Round(sr / 48000.0));
        var workSr = sr / decim;
        DecimateAvg(ref re, ref im, decim);
        if (re.Length < 8) return new byte[outSamples * 2];
        float[] audio;
        if (mode is "usb" or "lsb")
        {
            var zLen = re.Length;
            var n = NextPow2(zLen);
            var fre = new double[n];
            var fim = new double[n];
            for (var i = 0; i < zLen; i++)
            {
                fre[i] = re[i];
                fim[i] = im[i];
            }
            Fft.Transform(fre, fim);
            var half = bw * 0.5;
            for (var k = 0; k < n; k++)
            {
                var freq = (k <= n / 2 ? k : k - n) * workSr / n;
                var keep = mode == "usb"
                    ? freq >= 0.0 && freq <= half
                    : freq <= 0.0 && freq >= -half;
                if (!keep)
                {
                    fre[k] = 0;
                    fim[k] = 0;
                }
                else
                {
                    fim[k] = -fim[k];
                }
            }
            Fft.Transform(fre, fim);
            audio = new float[zLen];
            for (var i = 0; i < zLen; i++)
                audio[i] = (float)(fre[i] / n * 2.0);
        }
        else if (mode == "am")
        {
            var cutoff = Math.Max(500.0, Math.Min(bw * 0.5, workSr * 0.46));
            FirComplex(ref re, ref im, cutoff, workSr, 65);
            audio = new float[re.Length];
            double mean = 0;
            for (var i = 0; i < audio.Length; i++)
            {
                audio[i] = (float)Math.Sqrt(re[i] * re[i] + im[i] * im[i]);
                mean += audio[i];
            }
            mean /= Math.Max(1, audio.Length);
            for (var i = 0; i < audio.Length; i++) audio[i] -= (float)mean;
            audio = FirLowpass(audio, Math.Min(Math.Max(2500.0, bw * 0.5), Math.Min(6500.0, workSr * 0.45)),
                workSr, 65);
            for (var i = 0; i < audio.Length; i++) audio[i] *= 2f;
        }
        else if (mode == "nfm")
        {
            var bwEff = Math.Min(bw, workSr * 0.92);
            FirComplex(ref re, ref im, Math.Max(500.0, bwEff * 0.5), workSr, 65);
            var dev = Math.Max(1000.0, Math.Min(5000.0, bwEff * 0.4));
            audio = new float[re.Length];
            var scale = workSr / (2.0 * Math.PI * dev);
            for (var i = 1; i < re.Length; i++)
            {
                var pr = re[i] * re[i - 1] + im[i] * im[i - 1];
                var pi = im[i] * re[i - 1] - re[i] * im[i - 1];
                audio[i] = (float)(Math.Atan2(pi, pr) * scale);
            }
            audio = FirLowpass(audio, Math.Min(3400.0, workSr * 0.45), workSr, 65);
        }
        else // wfm
        {
            FirComplex(ref re, ref im, Math.Max(500.0, Math.Min(bw * 0.5, workSr * 0.46)), workSr, 65);
            audio = new float[re.Length];
            var scale = workSr / (2.0 * Math.PI * 75000.0);
            for (var i = 1; i < re.Length; i++)
            {
                var pr = re[i] * re[i - 1] + im[i] * im[i - 1];
                var pi = im[i] * re[i - 1] - re[i] * im[i - 1];
                audio[i] = (float)(Math.Atan2(pi, pr) * scale);
            }
        }

        var audio16 = Resample16k(audio, workSr);
        if (audio16.Length > 0)
        {
            double mean = 0;
            for (var i = 0; i < audio16.Length; i++) mean += audio16[i];
            mean /= audio16.Length;
            double sumsq = 0;
            for (var i = 0; i < audio16.Length; i++)
            {
                audio16[i] -= (float)mean;
                sumsq += audio16[i] * (double)audio16[i];
            }
            var rms = Math.Sqrt(sumsq / audio16.Length);
            if (rms > 1e-6)
            {
                var gain = Math.Min(12.0, Math.Max(0.25, 0.18 / rms));
                for (var i = 0; i < audio16.Length; i++) audio16[i] = (float)(audio16[i] * gain);
            }
        }
        var result = new byte[outSamples * 2];
        var haveOut = Math.Min(outSamples, audio16.Length);
        for (var i = 0; i < haveOut; i++)
        {
            var v = Math.Clamp(audio16[i], -1f, 1f);
            var s = (short)Math.Round(v * 32767.0);
            result[i * 2] = (byte)(s & 0xFF);
            result[i * 2 + 1] = (byte)((s >> 8) & 0xFF);
        }
        return result;
    }

    public List<IqScanSignal> ScanSignals(int fft = 4096, double thresholdDb = 10.0)
    {
        var n = PowerOfTwoClamped(fft, 256, 8192);
        const int blocks = 48;
        var sr = SampleRate;
        var window = Hann(n);
        var power = new double[n];
        long maxStart = Math.Max(0, TotalSamples - n);
        var usedBlocks = 0;
        for (var i = 0; i < blocks; i++)
        {
            var start = (long)Math.Round((double)maxStart * i / Math.Max(1, blocks - 1));
            var have = ReadIq(start, n, out var re, out var im);
            if (have <= 0) continue;
            var tmp = new double[n];
            AvgPowerFFT(re, im, 0, n, window, tmp);
            for (var j = 0; j < n; j++) power[j] += tmp[j];
            usedBlocks++;
        }
        var result = new List<IqScanSignal>();
        if (usedBlocks == 0) return result;
        var db = new double[n];
        for (var j = 0; j < n; j++)
        {
            power[j] /= usedBlocks;
            db[j] = 10.0 * Math.Log10(power[j] + 1e-15);
        }
        var noise = MedianCopy(db);
        var rel = new double[n];
        for (var j = 0; j < n; j++) rel[j] = db[j] - noise;
        var binHz = sr / n;
        var peaks = new List<(double level, int k, int width)>();
        for (var k = 3; k < n - 3; k++)
        {
            var level = rel[k];
            if (level < thresholdDb) continue;
            var isMax = true;
            for (var d = 1; d <= 3; d++)
                if (rel[k - d] > level || rel[k + d] > level) { isMax = false; break; }
            if (!isMax) continue;
            var left = k;
            while (left > 0 && rel[left] > level - 6.0) left--;
            var right = k;
            while (right < n - 1 && rel[right] > level - 6.0) right++;
            peaks.Add((level, k, Math.Max(1, right - left)));
        }
        peaks.Sort((a, b) => b.level.CompareTo(a.level));
        var picked = new List<IqScanSignal>();
        var minSep = Math.Max(binHz * 8.0, 8000.0);
        foreach (var (level, k, width) in peaks)
        {
            var offset = (k - n / 2.0 + 0.5) * binHz;
            if (picked.Any(p => Math.Abs(offset - p.OffsetHz) < minSep)) continue;
            picked.Add(new IqScanSignal
            {
                OffsetHz = offset,
                FreqHz = CenterFreq > 0 ? CenterFreq + offset : null,
                Db = Math.Round(level, 1),
                BandwidthHz = Math.Round(width * binHz),
            });
            if (picked.Count >= 32) break;
        }
        return picked;
    }

    private byte[] DemodDigitalChunk(double startS, double durationS, double offsetHz,
        string mode, double bwHz)
    {
        var duration = Math.Clamp(durationS, 0.05, 5.0);
        var sr = SampleRate;
        if (Math.Abs(offsetHz) > sr * 0.5)
            throw new InvalidOperationException("VFO поза смугою IQ-файлу");
        var bw = bwHz > 0 ? bwHz : DefaultBw(mode);
        bw = Math.Clamp(bw, 500.0, Math.Min(250000.0, sr * 0.95));
        var outSamples = (int)Math.Round(duration * 16000.0);
        if (outSamples <= 0) return Array.Empty<byte>();
        var targetBytes = outSamples * 2;
        var start = double.IsNaN(startS) ? 0.0 : Math.Max(0.0, startS);
        var key = mode + "|" + offsetHz.ToString("0.0", CultureInfo.InvariantCulture) +
                  "|" + bw.ToString("0.0", CultureInfo.InvariantCulture);
        lock (_digitalLock)
        {
            var reuse = _digital != null && _digital.Alive && _digital.Key == key &&
                         Math.Abs(_digital.NextStart - start) <= 0.05;
            var fresh = false;
            if (!reuse)
            {
                try { _digital?.Dispose(); } catch { /* ignore */ }
                _digital = null;
                _digital = new LocalDsdFme(mode) { Key = key };
                fresh = true;
                if (start > 0.05)
                {
                    var pre = Math.Min(0.5, start);
                    var warm = DigitalDiscriminator(start - pre, pre, offsetHz, bw);
                    if (warm.Length > 0)
                    {
                        _digital.Feed(warm);
                        Thread.Sleep(110);
                        _digital.ClearOutput();
                    }
                }
            }
            var disc = DigitalDiscriminator(start, duration, offsetHz, bw);
            if (disc.Length > 0) _digital!.Feed(disc);
            var raw = _digital!.ReadRaw(targetBytes, fresh ? 220 : 140);
            _digital.NextStart = start + duration;
            return LocalDsdFme.RawToPcm16(raw, mode, targetBytes);
        }
    }

    /// <summary>
    /// 48 kHz FM-discriminator PCM16 stream DSD-FME expects, built from an IQ
    /// slice with the VFO offset applied (same pipeline as the live tuner).
    /// </summary>
    private byte[] DigitalDiscriminator(double startS, double durationS,
        double offsetHz, double bw)
    {
        var sr = SampleRate;
        if (!(sr > 0) || durationS <= 0) return Array.Empty<byte>();
        var startSample = (long)Math.Round(Math.Max(0.0, startS) * sr);
        if (startSample >= TotalSamples) return Array.Empty<byte>();
        var count = (int)Math.Min(Math.Round(durationS * sr), TotalSamples - startSample);
        if (count < 16) return Array.Empty<byte>();
        var got = ReadIq(startSample, count, out var re, out var im);
        if (got < 16) return Array.Empty<byte>();
        var w = -2.0 * Math.PI * offsetHz / sr;
        var cw = Math.Cos(w);
        var sw = Math.Sin(w);
        var cosP = Math.Cos(w * startSample);
        var sinP = Math.Sin(w * startSample);
        for (var i = 0; i < got; i++)
        {
            var ri = re[i];
            var qi = im[i];
            re[i] = (float)(ri * cosP - qi * sinP);
            im[i] = (float)(ri * sinP + qi * cosP);
            var nc = cosP * cw - sinP * sw;
            var ns = sinP * cw + cosP * sw;
            cosP = nc;
            sinP = ns;
            if ((i & 4095) == 4095)
            {
                var ph = w * (startSample + i + 1);
                cosP = Math.Cos(ph);
                sinP = Math.Sin(ph);
            }
        }
        var decim = Math.Max(1, (int)Math.Round(sr / 48000.0));
        var workSr = sr / decim;
        DecimateAvg(ref re, ref im, decim);
        if (re.Length < 8) return Array.Empty<byte>();
        var cutoff = Math.Max(500.0, Math.Min(bw * 0.5, workSr * 0.45));
        FirComplex(ref re, ref im, cutoff, workSr, 65);
        var srcN = re.Length - 1;
        if (srcN < 1) return Array.Empty<byte>();
        var inst = new float[srcN];
        var scale = workSr / (2.0 * Math.PI) * 1.5;
        for (var i = 1; i < re.Length; i++)
        {
            var pr = re[i] * re[i - 1] + im[i] * im[i - 1];
            var pi = im[i] * re[i - 1] - re[i] * im[i - 1];
            inst[i - 1] = (float)(Math.Atan2(pi, pr) * scale);
        }
        var outN = Math.Max(1, (int)Math.Round(got * 48000.0 / sr));
        var pcm = new byte[outN * 2];
        for (var i = 0; i < outN; i++)
        {
            var pos = i * (double)srcN / outN;
            var lo = Math.Min(srcN - 1, (int)Math.Floor(pos));
            var hi = Math.Min(srcN - 1, lo + 1);
            var frac = pos - lo;
            var v = inst[lo] * (1.0 - frac) + inst[hi] * frac;
            var iv = (short)Math.Clamp(Math.Round(v), -32767.0, 32767.0);
            pcm[i * 2] = (byte)(iv & 0xFF);
            pcm[i * 2 + 1] = (byte)((iv >> 8) & 0xFF);
        }
        return pcm;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        StopDigital();
        lock (_ioLock)
        {
            try { _fs?.Dispose(); } catch { /* ignore */ }
            _fs = null;
        }
    }
}

/// <summary>
/// One local DSD-FME child process for offline digital voice playback
/// (P25 / DMR / NXDN / NXDN96) in the Windows client.
/// </summary>
internal sealed class LocalDsdFme : IDisposable
{
    private readonly Process _proc;
    private readonly Stream _stdin;
    private readonly object _lock = new();
    private readonly Queue<byte> _out = new();
    private readonly int _channels;
    private bool _disposed;

    public string Key { get; set; } = "";
    public double NextStart { get; set; }
    public bool Alive
    {
        get
        {
            try { return !_disposed && !_proc.HasExited; }
            catch { return false; }
        }
    }

    private static string ModeFlag(string mode) => mode switch
    {
        "p25" => "-ft",
        "dmr" => "-fs",
        "nxdn" => "-fi",
        "nxdn96" => "-fn",
        _ => throw new ArgumentException("unsupported digital mode: " + mode),
    };

    private static string? FindExe()
    {
        var env = Environment.GetEnvironmentVariable("SDRSCAN_DSD_FME");
        if (!string.IsNullOrWhiteSpace(env) && File.Exists(env)) return env;
        var dirs = new List<string>();
        try
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory);
            for (var i = 0; i < 8 && dir != null; i++, dir = dir.Parent)
            {
                dirs.Add(dir.FullName);
                dirs.Add(Path.Combine(dir.FullName, "dsd-fme"));
                dirs.Add(Path.Combine(dir.FullName, "vendor", "windows-dsd-fme"));
            }
        }
        catch { /* ignore */ }
        foreach (var root in new[]
                 {
                     Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                     Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),
                 })
        {
            if (string.IsNullOrWhiteSpace(root)) continue;
            dirs.Add(Path.Combine(root, "SDR Scan Server", "dsd-fme"));
            dirs.Add(Path.Combine(root, "SDR Scan Server"));
        }
        foreach (var dir in dirs)
        {
            try
            {
                var candidate = Path.Combine(dir, "dsd-fme.exe");
                if (File.Exists(candidate)) return candidate;
            }
            catch { /* ignore */ }
        }
        var path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (var part in path.Split(Path.PathSeparator))
        {
            if (string.IsNullOrWhiteSpace(part)) continue;
            try
            {
                var candidate = Path.Combine(part.Trim('"'), "dsd-fme.exe");
                if (File.Exists(candidate)) return candidate;
            }
            catch { /* ignore */ }
        }
        return null;
    }

    public LocalDsdFme(string mode)
    {
        var exe = FindExe() ??
                  throw new InvalidOperationException(
                      "DSD-FME не знайдено (потрібен для цифрових режимів P25/DMR/NXDN)");
        _channels = mode is "p25" or "dmr" ? 2 : 1;
        var psi = new ProcessStartInfo
        {
            FileName = exe,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            WorkingDirectory = Path.GetDirectoryName(exe) ?? Environment.CurrentDirectory,
        };
        foreach (var arg in new[]
                 {
                     ModeFlag(mode), "-i", "-", "-o", "-", "-s", "48000",
                 })
            psi.ArgumentList.Add(arg);
        try { psi.Environment["CYGWIN"] = "nodosfilewarning"; } catch { /* ignore */ }
        _proc = new Process { StartInfo = psi };
        if (!_proc.Start())
            throw new InvalidOperationException("не вдалося запустити DSD-FME");
        _stdin = _proc.StandardInput.BaseStream;
        new Thread(ReadLoop) { IsBackground = true }.Start();
        new Thread(ErrLoop) { IsBackground = true }.Start();
        Thread.Sleep(40);
        if (_proc.HasExited)
        {
            var code = _proc.ExitCode;
            Dispose();
            throw new InvalidOperationException($"DSD-FME завершився одразу (код {code})");
        }
    }

    private void ReadLoop()
    {
        try
        {
            var stream = _proc.StandardOutput.BaseStream;
            var buf = new byte[4096];
            int n;
            while ((n = stream.Read(buf, 0, buf.Length)) > 0)
            {
                lock (_lock)
                {
                    for (var i = 0; i < n; i++) _out.Enqueue(buf[i]);
                }
            }
        }
        catch { /* process closed */ }
    }

    private void ErrLoop()
    {
        try
        {
            var stream = _proc.StandardError.BaseStream;
            var buf = new byte[4096];
            while (stream.Read(buf, 0, buf.Length) > 0) { /* drain */ }
        }
        catch { /* process closed */ }
    }

    public void Feed(byte[] data)
    {
        if (data.Length == 0) return;
        try
        {
            _stdin.Write(data, 0, data.Length);
            _stdin.Flush();
        }
        catch { /* decoder exited */ }
    }

    public void ClearOutput()
    {
        lock (_lock) _out.Clear();
    }

    public byte[] ReadRaw(int targetBytes, int timeoutMs)
    {
        var frameBytes = _channels * 2;
        var rawTarget = _channels == 2 ? targetBytes : targetBytes / 2;
        var sw = Stopwatch.StartNew();
        while (true)
        {
            lock (_lock)
            {
                if (_out.Count >= rawTarget) break;
            }
            if (!Alive || sw.ElapsedMilliseconds >= timeoutMs) break;
            Thread.Sleep(3);
        }
        lock (_lock)
        {
            var available = _out.Count - (_out.Count % frameBytes);
            var take = Math.Min(available, rawTarget);
            take -= take % frameBytes;
            var raw = new byte[Math.Max(0, take)];
            for (var i = 0; i < take; i++) raw[i] = _out.Dequeue();
            return raw;
        }
    }

    public static byte[] RawToPcm16(byte[] raw, string mode, int targetBytes)
    {
        var channels = mode is "p25" or "dmr" ? 2 : 1;
        var frameBytes = channels * 2;
        var frames = raw.Length / frameBytes;
        var outBytes = new byte[targetBytes];
        if (frames <= 0) return outBytes;
        var mono = new short[frames];
        for (var i = 0; i < frames; i++)
        {
            var off = i * frameBytes;
            var s0 = (short)(raw[off] | (raw[off + 1] << 8));
            if (channels == 2)
            {
                var s1 = (short)(raw[off + 2] | (raw[off + 3] << 8));
                mono[i] = (short)(((int)s0 + s1) >> 1);
            }
            else
            {
                mono[i] = s0;
            }
        }
        var outSamples = targetBytes / 2;
        for (var i = 0; i < outSamples; i++)
        {
            var si = i / 2;
            short v;
            if (si >= frames) v = 0;
            else if ((i & 1) == 0) v = mono[si];
            else
            {
                var a = mono[si];
                var b = si + 1 < frames ? mono[si + 1] : a;
                v = (short)(((int)a + b) >> 1);
            }
            outBytes[2 * i] = (byte)(v & 0xFF);
            outBytes[2 * i + 1] = (byte)((v >> 8) & 0xFF);
        }
        return outBytes;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        try { _stdin.Dispose(); } catch { /* ignore */ }
        try
        {
            if (!_proc.HasExited)
            {
                _proc.Kill(true);
                _proc.WaitForExit(400);
            }
        }
        catch { /* ignore */ }
        try { _proc.Dispose(); } catch { /* ignore */ }
        lock (_lock) _out.Clear();
    }
}
