using Microsoft.UI.Dispatching;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using KickDropsMiner_WinUI.Pages;
using KickDropsMiner_WinUI.Services;

// To learn more about WinUI, the WinUI project structure,
// and more about our project templates, see: http://aka.ms/winui-project-info.

namespace KickDropsMiner_WinUI;

public sealed partial class MainWindow : Window
{
    public MainWindow()
    {
        InitializeComponent();
        NavVersionText.Text = $"v{System.Reflection.Assembly.GetExecutingAssembly().GetName().Version?.ToString(3)}";
        ProfileNavItem.DataContext = AppServices.State;

        ExtendsContentIntoTitleBar = true;
        SetTitleBar(AppTitleBar);
        AppWindow.TitleBar.PreferredHeightOption = TitleBarHeightOption.Tall;
        var iconPath = Path.Combine(AppContext.BaseDirectory, "Assets", "AppIcon.ico");
        if (File.Exists(iconPath))
        {
            AppWindow.SetIcon(iconPath);
        }
        if (Content is FrameworkElement root)
        {
            root.RequestedTheme = AppServices.State.ThemeMode switch
            {
                "light" => ElementTheme.Light,
                "dark" => ElementTheme.Dark,
                _ => ElementTheme.Default
            };
        }
        NavFrame.Navigate(typeof(HomePage));
        if (Content is FrameworkElement shown)
        {
            // Once after an update: what changed in this version (older versions folded).
            shown.Loaded += async (_, _) =>
            {
                try
                {
                    await WhatsNew.ShowAsync(shown.XamlRoot);
                }
                catch (Exception ex)
                {
                    System.Diagnostics.Debug.WriteLine($"What's new failed: {ex.Message}");
                }
            };
        }
        AppWindow.Closing += AppWindow_Closing;
        // Save watch progress and close every Chrome window before the app exits.
        Closed += (_, _) =>
        {
            (Application.Current as App)?.DisposeTray();
            AppServices.Bridge.Shutdown();
        };
        StartUpdateTimer();
    }

    private UpdateInfo? _pendingUpdate;
    private DispatcherQueueTimer? _updateTimer;

    private void AppWindow_Closing(AppWindow sender, AppWindowClosingEventArgs args)
    {
        if (App.IsExiting || !AppServices.State.CloseToTray)
        {
            return;
        }

        // Keep watching in the background; the tray icon brings the window back.
        args.Cancel = true;
        sender.Hide();
        (Application.Current as App)?.OnHiddenToTray();
    }

    private void StartUpdateTimer()
    {
        _updateTimer = DispatcherQueue.CreateTimer();
        _updateTimer.Interval = TimeSpan.FromHours(12);
        _updateTimer.Tick += (_, _) => _ = CheckForUpdatesAsync(userRequested: false);
        _updateTimer.Start();
    }

    /// <summary>Looks for a newer release and shows the update banner when there is one.</summary>
    public async Task<UpdateInfo?> CheckForUpdatesAsync(bool userRequested)
    {
        var update = await UpdateService.CheckAsync();
        DispatcherQueue.TryEnqueue(() =>
        {
            if (update is null)
            {
                if (userRequested && _pendingUpdate is null)
                {
                    UpdateBar.IsOpen = false;
                }
                return;
            }

            var isNew = _pendingUpdate?.Version != update.Version;
            _pendingUpdate = update;
            UpdateBar.Message = $"Version {update.Version.ToString(3)} is ready (you have {UpdateService.CurrentVersion.ToString(3)}). Progress and accounts are kept.";
            UpdateInstallButton.Content = update.SetupUrl is null ? "Open release page" : "Install update";
            UpdateInstallButton.IsEnabled = true;
            UpdateBar.IsOpen = true;
            if (isNew && !userRequested)
            {
                Notifier.Show("Update available", $"StreamDrop Miner {update.Version.ToString(3)} is ready to install.");
            }
        });
        return update;
    }

    private async void UpdateInstall_Click(object sender, RoutedEventArgs e)
    {
        if (_pendingUpdate is null)
        {
            return;
        }

        if (_pendingUpdate.SetupUrl is null)
        {
            UpdateService.OpenPage(_pendingUpdate.PageUrl);
            return;
        }

        UpdateInstallButton.IsEnabled = false;
        UpdateBar.Message = "Downloading the installer...";
        if (await UpdateService.DownloadAndRunAsync(_pendingUpdate))
        {
            // The installer replaces the app files, so quit cleanly first.
            (Application.Current as App)?.ExitApplication();
        }
        else
        {
            UpdateBar.Message = "The download failed. The release page was opened instead.";
            UpdateInstallButton.IsEnabled = true;
        }
    }

    private void TitleBar_PaneToggleRequested(TitleBar sender, object args)
    {
        NavView.IsPaneOpen = !NavView.IsPaneOpen;
    }

    private void TitleBar_BackRequested(TitleBar sender, object args)
    {
        NavFrame.GoBack();
    }

    private async void ProfilePicker_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        // Only a choice made in the picker is saved; updates from the backend set the same account.
        if (ProfilePicker.SelectedItem is not Models.AccountItem account || account.Id == AppServices.State.Profile?.Id)
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new { profile_account = account.Id });
        if (result.HasValue)
        {
            AppServices.State.ApplyBackendState(result.Value);
        }
    }

    private void NavView_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
    {
        if (args.IsSettingsSelected)
        {
            NavFrame.Navigate(typeof(SettingsPage));
        }
        else if (args.SelectedItem is NavigationViewItem item)
        {
            switch (item.Tag)
            {
                case "main":
                    NavFrame.Navigate(typeof(HomePage));
                    break;
                case "drops":
                    NavFrame.Navigate(typeof(AboutPage));
                    break;
                case "points":
                    NavFrame.Navigate(typeof(PointsPage));
                    break;
                case "subscriptions":
                    NavFrame.Navigate(typeof(SubscriptionsPage));
                    break;
                case "rewards":
                    NavFrame.Navigate(typeof(RewardsPage));
                    break;
                case "logging":
                    NavFrame.Content = new LoggingPage();
                    break;
                case "accounts":
                    NavFrame.Navigate(typeof(AccountsPage));
                    break;
                case "settings":
                    NavFrame.Navigate(typeof(SettingsPage));
                    break;
                case "about":
                    NavFrame.Navigate(typeof(AppAboutPage));
                    break;
                default:
                    throw new InvalidOperationException($"Unknown navigation item tag: {item.Tag}");
            }
        }
    }
}
