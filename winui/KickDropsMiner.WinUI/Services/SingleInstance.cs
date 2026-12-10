namespace KickDropsMiner_WinUI.Services;

/// <summary>
/// Keeps one app per user: two instances would run two backends on the same data.
/// A second launch asks the running one to show its window and then exits.
/// </summary>
public static class SingleInstance
{
    private const string MutexName = @"Local\KickDropsMiner.SingleInstance";
    private const string ShowEventName = @"Local\KickDropsMiner.Show";
    private static Mutex? _mutex;
    private static EventWaitHandle? _showEvent;

    public static bool TryAcquire()
    {
        _mutex = new Mutex(initiallyOwned: true, MutexName, out var createdNew);
        if (!createdNew)
        {
            _mutex.Dispose();
            _mutex = null;
            return false;
        }

        _showEvent = new EventWaitHandle(false, EventResetMode.AutoReset, ShowEventName);
        return true;
    }

    public static void SignalRunningInstance()
    {
        try
        {
            if (EventWaitHandle.TryOpenExisting(ShowEventName, out var handle))
            {
                using (handle)
                {
                    handle.Set();
                }
            }
        }
        catch
        {
            // Nothing to show.
        }
    }

    public static void ListenForShowRequests(Action onShow)
    {
        var handle = _showEvent;
        if (handle is null)
        {
            return;
        }

        var thread = new Thread(() =>
        {
            while (true)
            {
                try
                {
                    handle.WaitOne();
                }
                catch
                {
                    return;
                }

                onShow();
            }
        })
        {
            IsBackground = true,
            Name = "SingleInstanceListener"
        };
        thread.Start();
    }
}
