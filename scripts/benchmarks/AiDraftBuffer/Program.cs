using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Services.Ai;

// Synthetic CPU/allocation comparison only. A manual timer advances 100 ms per
// 100 deltas, keeping flush counts reproducible without wall-clock sleeps or UI.
if (args.Length != 1) throw new ArgumentException("Supply one new JSON report path.");
string output = Path.GetFullPath(args[0]);
using var destination = new FileStream(output, FileMode.CreateNew, FileAccess.Write);
string delta = "中🙂" + new string('x', 97); // 100 UTF-16 characters per delta.
const int count = 10_000, repeats = 5;
string expected = string.Concat(Enumerable.Repeat(delta, count));
using var sourceStream = typeof(AiDraftTextBuffer).Assembly.GetManifestResourceStream("BufferSource")!;
string sourceHash = Convert.ToHexStringLower(SHA256.HashData(sourceStream));
string resultHash = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(expected)));

(bool valid, int publications) Baseline()
{
    string text = "";
    for (int i = 0; i < count; i++) text += delta;
    return (text == expected, count);
}

(bool valid, int publications) Buffered()
{
    string text = "";
    int publications = 0;
    var clock = new ManualClock();
    using var buffer = new AiDraftTextBuffer(1_000_000, action => action(),
        value => { text = value; publications++; }, () => true, clock);
    for (int i = 0; i < count; i++)
    {
        if (!buffer.TryAppend(delta)) throw new Exception("Unexpected budget rejection.");
        if ((i + 1) % 100 == 0) clock.Fire();
    }
    buffer.FlushAccepted();
    return (text == expected, publications);
}

object Measure(bool buffered, int iteration)
{
    GC.Collect(); GC.WaitForPendingFinalizers(); GC.Collect();
    long allocatedBefore = GC.GetAllocatedBytesForCurrentThread();
    long start = Stopwatch.GetTimestamp();
    var (valid, publications) = buffered ? Buffered() : Baseline();
    double milliseconds = Stopwatch.GetElapsedTime(start).TotalMilliseconds;
    long allocatedBytes = GC.GetAllocatedBytesForCurrentThread() - allocatedBefore;
    if (!valid) throw new Exception("Comparison changed the output.");
    return new { path = buffered ? "production_buffer" : "string_concatenation", iteration,
        milliseconds, allocatedBytes, publications, outputMatches = valid };
}

// Warm JIT and run alternating orders so either path is first equally often.
_ = Buffered(); _ = Baseline();
var samples = new List<object>();
for (int i = 0; i < repeats; i++)
{
    samples.Add(Measure(i % 2 == 1, i));
    samples.Add(Measure(i % 2 == 0, i));
}
JsonSerializer.Serialize(destination, new
{
    syntheticOnly = true, deltaCount = count, deltaUtf16Characters = delta.Length,
    totalUtf16Characters = expected.Length, timerWindowMilliseconds = 100,
    deltasPerWindow = 100, repeats, sourceSha256 = sourceHash, resultSha256 = resultHash,
    runtime = System.Runtime.InteropServices.RuntimeInformation.FrameworkDescription,
    os = System.Runtime.InteropServices.RuntimeInformation.OSDescription,
    samples,
    limits = "CPU helper only; excludes UI rendering, dispatch, IPC and provider/network latency. " +
        "Current-thread allocation is cumulative managed allocation, not retained memory or RSS. " +
        "Full-string snapshots still copy the current prefix once per visible flush."
}, new JsonSerializerOptions { WriteIndented = true });
Console.WriteLine(output);

sealed class ManualClock : TimeProvider
{
    private ManualTimer? timer;
    public override ITimer CreateTimer(TimerCallback callback, object? state, TimeSpan dueTime, TimeSpan period) =>
        timer = new ManualTimer(callback, state);
    public void Fire() => timer!.Fire();
    private sealed class ManualTimer(TimerCallback callback, object? state) : ITimer
    {
        private bool disposed;
        public void Fire() { if (!disposed) callback(state); }
        public bool Change(TimeSpan dueTime, TimeSpan period) => throw new NotSupportedException();
        public void Dispose() => disposed = true;
        public ValueTask DisposeAsync() { Dispose(); return ValueTask.CompletedTask; }
    }
}
