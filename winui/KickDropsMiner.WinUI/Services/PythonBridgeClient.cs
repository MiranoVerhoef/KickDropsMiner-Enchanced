using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;

namespace KickDropsMiner_WinUI.Services;

public sealed class PythonBridgeClient
{
    private readonly Dictionary<string, TaskCompletionSource<JsonElement>> _pending = [];
    private readonly object _sync = new();
    private readonly SemaphoreSlim _writeLock = new(1, 1);
    private readonly SemaphoreSlim _startLock = new(1, 1);
    private Process? _process;
    private int _nextId;
    private bool _shuttingDown;

    public event Action<JsonElement>? EventReceived;

    public async Task<JsonElement?> SendCommandAsync(string command, object? payload = null)
    {
        await EnsureStartedAsync().ConfigureAwait(false);

        Process process;
        string requestId;
        TaskCompletionSource<JsonElement> completion;

        lock (_sync)
        {
            if (_process is null || _process.HasExited)
            {
                AppServices.State.AddLog("Bridge", "", "Automation backend is not running.");
                return null;
            }

            process = _process;
            requestId = Interlocked.Increment(ref _nextId).ToString();
            completion = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
            _pending[requestId] = completion;
        }

        var request = JsonSerializer.Serialize(new Dictionary<string, object?>
        {
            ["id"] = requestId,
            ["command"] = command,
            ["payload"] = payload
        });

        try
        {
            // StreamWriter does not allow overlapping writes.
            await _writeLock.WaitAsync().ConfigureAwait(false);
            try
            {
                await process.StandardInput.WriteLineAsync(request).ConfigureAwait(false);
                await process.StandardInput.FlushAsync().ConfigureAwait(false);
            }
            finally
            {
                _writeLock.Release();
            }
        }
        catch (Exception ex)
        {
            RemovePending(requestId);
            AppServices.State.AddLog("Bridge", "", $"Could not send {command}: {ex.Message}");
            return null;
        }

        var timeout = CommandTimeout(command);
        var completed = await Task.WhenAny(completion.Task, Task.Delay(timeout)).ConfigureAwait(false);
        if (completed != completion.Task)
        {
            RemovePending(requestId);
            AppServices.State.AddLog("Bridge", "", $"Backend command timed out: {command}");
            return null;
        }

        try
        {
            return await completion.Task.ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            AppServices.State.AddLog("Bridge", "", $"{command} failed: {ex.Message}");
            return null;
        }
    }

    public async Task EnsureStartedAsync()
    {
        if (_shuttingDown)
        {
            return;
        }

        await _startLock.WaitAsync().ConfigureAwait(false);
        try
        {
            lock (_sync)
            {
                if (_process is not null && !_process.HasExited)
                {
                    return;
                }
            }

            var startInfo = CreateStartInfo();
            if (startInfo is null)
            {
                AppServices.State.AddLog("Bridge", "", "Automation backend is not installed.");
                return;
            }

            Process? process;
            try
            {
                process = Process.Start(startInfo);
            }
            catch (Exception ex)
            {
                AppServices.State.AddLog("Bridge", "", $"Could not start the automation backend: {ex.Message}");
                return;
            }

            if (process is null)
            {
                AppServices.State.AddLog("Bridge", "", "Could not start the automation backend.");
                return;
            }

            // Chrome and chromedriver are started by the backend; the job makes Windows
            // close all of them when this app exits, even after a crash.
            ChildProcessJob.Add(process);
            process.EnableRaisingEvents = true;
            process.Exited += (_, _) => OnProcessExited(process);

            lock (_sync)
            {
                _process = process;
            }

            _ = Task.Run(() => ReadStdoutAsync(process));
            _ = Task.Run(() => ReadStderrAsync(process));
            await Task.Delay(150).ConfigureAwait(false);
        }
        finally
        {
            _startLock.Release();
        }
    }

    /// <summary>
    /// Asks the backend to save progress and close Chrome, then waits briefly.
    /// Safe to call from the UI thread when the window closes.
    /// </summary>
    public void Shutdown(int waitMilliseconds = 8000)
    {
        _shuttingDown = true;
        Process? process;
        lock (_sync)
        {
            process = _process;
        }

        if (process is null || process.HasExited)
        {
            return;
        }

        try
        {
            if (_writeLock.Wait(1000))
            {
                try
                {
                    process.StandardInput.WriteLine("{\"id\":\"shutdown\",\"command\":\"shutdown\",\"payload\":{}}");
                    process.StandardInput.Flush();
                    process.StandardInput.Close();
                }
                finally
                {
                    _writeLock.Release();
                }
            }

            if (!process.WaitForExit(waitMilliseconds))
            {
                process.Kill(entireProcessTree: true);
            }
        }
        catch
        {
            try
            {
                process.Kill(entireProcessTree: true);
            }
            catch
            {
                // The job object still closes it when the app exits.
            }
        }
    }

    private static ProcessStartInfo? CreateStartInfo()
    {
        ProcessStartInfo startInfo;
        if (File.Exists(AppPaths.BundledBackend))
        {
            startInfo = new ProcessStartInfo
            {
                FileName = AppPaths.BundledBackend,
                Arguments = "--daemon",
                WorkingDirectory = Path.GetDirectoryName(AppPaths.BundledBackend)!,
            };
        }
        else
        {
            // Development checkout: run the sources with the Python on PATH.
            var bridge = Path.Combine(AppPaths.CodeRoot, "winui_bridge.py");
            if (!File.Exists(bridge))
            {
                return null;
            }

            startInfo = new ProcessStartInfo
            {
                FileName = "python",
                Arguments = $"\"{bridge}\" --daemon",
                WorkingDirectory = AppPaths.CodeRoot,
            };
        }

        startInfo.RedirectStandardInput = true;
        startInfo.RedirectStandardOutput = true;
        startInfo.RedirectStandardError = true;
        startInfo.UseShellExecute = false;
        startInfo.CreateNoWindow = true;
        startInfo.StandardOutputEncoding = Encoding.UTF8;
        startInfo.StandardErrorEncoding = Encoding.UTF8;
        startInfo.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        startInfo.Environment["PYTHONIOENCODING"] = "utf-8";
        startInfo.Environment["KDM_DATA_DIR"] = AppPaths.DataDir;
        startInfo.Environment["KDM_LEGACY_DATA_DIR"] = AppPaths.LegacyDataDir;
        return startInfo;
    }

    private void OnProcessExited(Process process)
    {
        List<TaskCompletionSource<JsonElement>> pending;
        lock (_sync)
        {
            if (!ReferenceEquals(_process, process))
            {
                return;
            }

            pending = [.. _pending.Values];
            _pending.Clear();
        }

        foreach (var completion in pending)
        {
            completion.TrySetException(new InvalidOperationException("the automation backend stopped"));
        }

        if (!_shuttingDown)
        {
            var code = SafeExitCode(process);
            AppServices.State.AddLog("Bridge", "", $"Automation backend stopped (exit code {code}). It restarts on the next action.");
        }
    }

    private static int SafeExitCode(Process process)
    {
        try
        {
            return process.ExitCode;
        }
        catch
        {
            return -1;
        }
    }

    private void RemovePending(string requestId)
    {
        lock (_sync)
        {
            _pending.Remove(requestId);
        }
    }

    private async Task ReadStdoutAsync(Process process)
    {
        while (true)
        {
            string? line;
            try
            {
                line = await process.StandardOutput.ReadLineAsync().ConfigureAwait(false);
            }
            catch
            {
                break;
            }

            if (line is null)
            {
                break;
            }

            if (string.IsNullOrWhiteSpace(line))
            {
                continue;
            }

            try
            {
                using var document = JsonDocument.Parse(line);
                var root = document.RootElement.Clone();

                if (root.TryGetProperty("event", out var eventElement))
                {
                    EventReceived?.Invoke(eventElement.Clone());
                    continue;
                }

                if (!root.TryGetProperty("id", out var idElement) || idElement.ValueKind != JsonValueKind.String)
                {
                    continue;
                }

                var id = idElement.GetString();
                if (id is null)
                {
                    continue;
                }

                TaskCompletionSource<JsonElement>? completion;
                lock (_sync)
                {
                    if (_pending.TryGetValue(id, out completion))
                    {
                        _pending.Remove(id);
                    }
                }

                if (completion is null)
                {
                    continue;
                }

                if (root.TryGetProperty("result", out var result))
                {
                    completion.TrySetResult(result.Clone());
                }
                else if (root.TryGetProperty("error", out var error))
                {
                    completion.TrySetException(new InvalidOperationException(error.GetString()));
                }
            }
            catch (Exception ex)
            {
                AppServices.State.AddLog("Bridge", "", $"Could not parse backend output: {ex.Message}");
            }
        }
    }

    private static async Task ReadStderrAsync(Process process)
    {
        while (true)
        {
            string? line;
            try
            {
                line = await process.StandardError.ReadLineAsync().ConfigureAwait(false);
            }
            catch
            {
                break;
            }

            if (line is null)
            {
                break;
            }

            if (!string.IsNullOrWhiteSpace(line) && ShouldLogBridgeLine(line))
            {
                AppServices.State.AddLog("Bridge", "", line);
            }
        }
    }

    private static bool ShouldLogBridgeLine(string line)
    {
        var trimmed = line.Trim();
        if (trimmed.Length == 0)
        {
            return false;
        }

        return !(trimmed.StartsWith("Stacktrace:", StringComparison.OrdinalIgnoreCase)
            || trimmed.StartsWith("at ", StringComparison.OrdinalIgnoreCase)
            || trimmed.Contains("undetected_chromedriver!", StringComparison.OrdinalIgnoreCase)
            || trimmed.Contains("KERNEL32!", StringComparison.OrdinalIgnoreCase)
            || trimmed.Contains("ntdll!", StringComparison.OrdinalIgnoreCase)
            || trimmed.Contains("(Session info:", StringComparison.OrdinalIgnoreCase));
    }

    private static TimeSpan CommandTimeout(string command)
    {
        return command switch
        {
            "start_queue" => TimeSpan.FromSeconds(15),
            "start_login" => TimeSpan.FromSeconds(90),
            "fetch_drops" => TimeSpan.FromMinutes(3),
            "sync_progress" => TimeSpan.FromMinutes(3),
            "check_accounts" => TimeSpan.FromMinutes(2),
            _ => TimeSpan.FromSeconds(30),
        };
    }
}

/// <summary>
/// A Windows job object with KILL_ON_JOB_CLOSE: every process added to it (and its
/// children) is closed by Windows when this app process ends.
/// </summary>
internal static class ChildProcessJob
{
    private const int JobObjectExtendedLimitInformation = 9;
    private const uint JobObjectLimitKillOnJobClose = 0x00002000;
    private static readonly IntPtr Handle = Create();

    public static void Add(Process process)
    {
        if (Handle == IntPtr.Zero)
        {
            return;
        }

        try
        {
            AssignProcessToJobObject(Handle, process.Handle);
        }
        catch
        {
            // Best effort: shutdown still closes Chrome through the backend.
        }
    }

    private static IntPtr Create()
    {
        try
        {
            var handle = CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero)
            {
                return IntPtr.Zero;
            }

            var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JobObjectLimitKillOnJobClose;
            var length = Marshal.SizeOf<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>();
            var pointer = Marshal.AllocHGlobal(length);
            try
            {
                Marshal.StructureToPtr(info, pointer, false);
                SetInformationJobObject(handle, JobObjectExtendedLimitInformation, pointer, (uint)length);
            }
            finally
            {
                Marshal.FreeHGlobal(pointer);
            }

            return handle;
        }
        catch
        {
            return IntPtr.Zero;
        }
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string? lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr hJob, int infoType, IntPtr lpJobObjectInfo, uint cbJobObjectInfoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }
}
