using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;
using Xunit;

namespace NativeApp.Tests;

public sealed class AiDraftTextBufferTests
{
    [Fact]
    public void BurstsPaintOnceThenCoalesceOnUiQueueWithoutLosingTextOrExceedingBudget()
    {
        var clock = new ManualClock();
        var queue = new Queue<Action>();
        var painted = new List<string>();
        using var buffer = new AiDraftTextBuffer(3000, queue.Enqueue, painted.Add, () => true, clock);
        for (int i = 0; i < 1000; i++) Assert.True(buffer.TryAppend("中🙂"));
        Assert.Equal("中🙂", Assert.Single(painted));
        Assert.Equal(1, clock.Created);
        Assert.False(buffer.TryAppend("溢出"));
        clock.Fire();
        Assert.Single(painted); // Timer only posts; rendering happens on the UI queue.
        Assert.Single(queue)();
        Assert.Equal(string.Concat(Enumerable.Repeat("中🙂", 1000)), painted.Last());
        Assert.Equal(2, painted.Count);
        buffer.FlushAccepted();
        Assert.Equal(2, painted.Count);
    }

    [Fact]
    public void FlushesAreBoundedByTimeWindowsRatherThanDeltaCount()
    {
        var clock = new ManualClock();
        var painted = new List<string>();
        using var buffer = new AiDraftTextBuffer(AiBudgets.MaxResultChars, action => action(), painted.Add, () => true, clock);
        for (int window = 0; window < 10; window++)
        {
            for (int i = 0; i < 1000; i++) Assert.True(buffer.TryAppend("x"));
            clock.Fire();
        }
        Assert.Equal(11, painted.Count); // First paint plus one publication per 100 ms window.
        Assert.Equal(new string('x', 10_000), painted.Last());
        Assert.Equal(10, clock.Created);
    }

    [Fact]
    public void DisposedQueuedCallbackCannotOverwriteFinalOrClearedResult()
    {
        var clock = new ManualClock();
        var queue = new Queue<Action>();
        string result = "";
        using var buffer = new AiDraftTextBuffer(100, queue.Enqueue, value => result = value, () => true, clock);
        Assert.True(buffer.TryAppend("first"));
        Assert.True(buffer.TryAppend("tail"));
        clock.Fire();
        buffer.Dispose();
        result = "verified final";
        Assert.Single(queue)();
        Assert.Equal("verified final", result);
        result = "";
        Assert.Single(queue)(); // Even an already queued callback delivered again cannot resurrect text.
        Assert.Empty(result);
        Assert.False(buffer.TryAppend("late"));
    }

    [Fact]
    public void ExpiredGenerationSuppressesTimerButExplicitStopRetainsPreviouslyAcceptedText()
    {
        var clock = new ManualClock();
        var painted = new List<string>();
        bool current = true;
        using var buffer = new AiDraftTextBuffer(100, action => action(), painted.Add, () => current, clock);
        Assert.True(buffer.TryAppend("first"));
        Assert.True(buffer.TryAppend("tail"));
        current = false;
        clock.Fire();
        Assert.Equal("first", Assert.Single(painted));
        buffer.FlushAccepted();
        Assert.Equal("firsttail", painted.Last());
    }

    [Fact]
    public void OldQueuedTimerDoesNotFlushNewTailOrCancelItsNewTimer()
    {
        var clock = new ManualClock();
        var queue = new Queue<Action>();
        var painted = new List<string>();
        using var buffer = new AiDraftTextBuffer(100, queue.Enqueue, painted.Add, () => true, clock);
        Assert.True(buffer.TryAppend("first"));
        Assert.True(buffer.TryAppend("tail"));
        clock.Fire();
        buffer.FlushAccepted();
        Assert.True(buffer.TryAppend("new"));
        queue.Dequeue()(); // Was queued before the explicit flush.
        Assert.Equal("firsttail", painted.Last());
        clock.Fire();
        queue.Dequeue()();
        Assert.Equal("firsttailnew", painted.Last());
    }

    private sealed class ManualClock : TimeProvider
    {
        private ManualTimer? active;
        public int Created { get; private set; }
        public override ITimer CreateTimer(TimerCallback callback, object? state, TimeSpan dueTime, TimeSpan period)
        {
            Assert.Equal(TimeSpan.FromMilliseconds(100), dueTime);
            Assert.Equal(Timeout.InfiniteTimeSpan, period);
            Assert.True(active is null || active.Disposed);
            Created++;
            return active = new ManualTimer(callback, state);
        }
        public void Fire() => active!.Fire();
    }

    private sealed class ManualTimer(TimerCallback callback, object? state) : ITimer
    {
        public bool Disposed { get; private set; }
        public void Fire() { Assert.False(Disposed); callback(state); }
        public bool Change(TimeSpan dueTime, TimeSpan period) => throw new NotSupportedException();
        public void Dispose() => Disposed = true;
        public ValueTask DisposeAsync() { Dispose(); return ValueTask.CompletedTask; }
    }
}
