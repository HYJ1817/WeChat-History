using System.Text;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Bounded draft text with immediate first paint and at most one pending UI flush.</summary>
internal sealed class AiDraftTextBuffer(
    int maxCharacters, Action<Action> enqueue, Action<string> publish, Func<bool> canPublish,
    TimeProvider? clock = null) : IDisposable
{
    internal static readonly TimeSpan FlushInterval = TimeSpan.FromMilliseconds(100);
    private readonly object gate = new();
    private readonly StringBuilder text = new();
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private ITimer? timer;
    private int publishedLength;
    private long ticket;
    private bool pending, disposed;

    internal bool TryAppend(string delta)
    {
        lock (gate)
        {
            if (disposed || (long)text.Length + delta.Length > maxCharacters) return false;
            text.Append(delta);
            if (text.Length == publishedLength) return true;
            if (publishedLength == 0) Publish();
            else if (!pending)
            {
                pending = true;
                long current = ++ticket;
                timer = time.CreateTimer(_ => enqueue(() => FlushScheduled(current)), null,
                    FlushInterval, Timeout.InfiniteTimeSpan);
            }
            return true;
        }
    }

    private void FlushScheduled(long current)
    {
        lock (gate)
        {
            if (disposed || !pending || current != ticket) return;
            CancelScheduled();
            if (canPublish()) Publish();
        }
    }

    // Copy/save/cancel may retain text already accepted under the run's guard.
    // They never accept another provider update or authorize citation navigation.
    internal void FlushAccepted()
    {
        lock (gate)
        {
            if (disposed) return;
            CancelScheduled();
            Publish();
        }
    }

    private void Publish()
    {
        if (text.Length == publishedLength) return;
        publishedLength = text.Length;
        publish(text.ToString());
    }

    private void CancelScheduled()
    {
        ++ticket; pending = false;
        timer?.Dispose(); timer = null;
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            CancelScheduled();
            text.Clear();
        }
    }
}
