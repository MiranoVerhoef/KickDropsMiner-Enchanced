using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;

namespace KickDropsMiner_WinUI;

/// <summary>
/// Provides application-specific behavior to supplement the default Application class.
/// </summary>
public partial class App : Application
{
    private MainWindow? _window;
    private TrayIcon? _tray;
    private bool _trayHintShown;

    public static MainWindow? MainWindow { get; private set; }

    /// <summary>True once the user chose Exit; closing the window then really quits.</summary>
    public static bool IsExiting { get; private set; }

    public App()
    {
        InitializeComponent();
        // Write what went wrong next to the user's data, so a crash can be diagnosed.
        UnhandledException += (_, e) => WriteCrashLog("UI", e.Exception);
        AppDomain.CurrentDomain.UnhandledException += (_, e) => WriteCrashLog("AppDomain", e.ExceptionObject as Exception);
        TaskScheduler.UnobservedTaskException += (_, e) => WriteCrashLog("Task", e.Exception);
    }

    private static void WriteCrashLog(string source, Exception? exception)
    {
        try
        {
            var path = System.IO.Path.Combine(AppPaths.DataDir, "crash.log");
            System.IO.File.AppendAllText(path,
                $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {source} v{typeof(App).Assembly.GetName().Version}{Environment.NewLine}{exception}{Environment.NewLine}{Environment.NewLine}");
        }
        catch
        {
        }
    }

    protected override void OnLaunched(Microsoft.UI.Xaml.LaunchActivatedEventArgs args)
    {
        if (!SingleInstance.TryAcquire())
        {
            SingleInstance.SignalRunningInstance();
            Exit();
            return;
        }

        Notifier.Register();
        Notifier.Activated += () => _window?.DispatcherQueue.TryEnqueue(ShowMainWindow);

        _window = new MainWindow();
        MainWindow = _window;
        SingleInstance.ListenForShowRequests(() => _window.DispatcherQueue.TryEnqueue(ShowMainWindow));
        CreateTray();
        _ = AppServices.Bridge.EnsureStartedAsync();

        var startMinimized = Environment.GetCommandLineArgs()
            .Any(arg => string.Equals(arg, StartupRegistration.MinimizedArgument, StringComparison.OrdinalIgnoreCase));
        if (!startMinimized)
        {
            _window.Activate();
        }

        _ = _window.CheckForUpdatesAsync(userRequested: false);
    }

    public void ShowMainWindow()
    {
        if (_window is null)
        {
            return;
        }

        _window.AppWindow.Show();
        if (_window.AppWindow.Presenter is Microsoft.UI.Windowing.OverlappedPresenter presenter
            && presenter.State == Microsoft.UI.Windowing.OverlappedPresenterState.Minimized)
        {
            presenter.Restore();
        }

        _window.Activate();
    }

    /// <summary>Called when the window is hidden to the tray instead of closed.</summary>
    public void OnHiddenToTray()
    {
        if (_trayHintShown)
        {
            return;
        }

        _trayHintShown = true;
        Notifier.Show("StreamDrop Miner is still running", "It keeps watching in the background. Right-click the tray icon to exit.");
    }

    public void ExitApplication()
    {
        IsExiting = true;
        _tray?.Dispose();
        _tray = null;
        AppServices.Bridge.Shutdown();
        Notifier.Unregister();
        _window?.Close();
        Exit();
    }

    public void DisposeTray()
    {
        _tray?.Dispose();
        _tray = null;
    }

    private void CreateTray()
    {
        try
        {
            _tray = new TrayIcon(Path.Combine(AppContext.BaseDirectory, "Assets", "AppIcon.ico"), "StreamDrop Miner")
            {
                IsQueueRunning = () => AppServices.State.QueueRunning
            };
            _tray.OpenRequested += ShowMainWindow;
            _tray.ExitRequested += ExitApplication;
            _tray.CheckUpdatesRequested += () => _ = _window?.CheckForUpdatesAsync(userRequested: true);
            _tray.ToggleQueueRequested += async () =>
            {
                var command = AppServices.State.QueueRunning ? "stop_queue" : "start_queue";
                var result = await AppServices.Bridge.SendCommandAsync(command);
                if (result.HasValue)
                {
                    _window?.DispatcherQueue.TryEnqueue(() => AppServices.State.ApplyBackendState(result.Value));
                }
            };
            AppServices.State.PropertyChanged += (_, e) =>
            {
                if (e.PropertyName == nameof(AppState.StatusText))
                {
                    _tray?.SetTooltip($"StreamDrop Miner - {AppServices.State.StatusText}");
                }
            };
        }
        catch
        {
            _tray = null;
        }
    }
}
