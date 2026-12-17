using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class SettingsPage : Page
{
    public AppState State => AppServices.State;
    private bool _loading = true;

    public SettingsPage()
    {
        InitializeComponent();
        _ = LoadAsync();
    }

    private async Task LoadAsync()
    {
        _loading = true;
        await State.RefreshFromBridgeAsync();
        MuteSwitch.IsOn = State.Mute;
        HidePlayerSwitch.IsOn = State.HidePlayer;
        MiniPlayerSwitch.IsOn = State.MiniPlayer;
        SetStreamQualitySelection(State.StreamQuality);
        AutoStartSwitch.IsOn = State.AutoStart;
        AutoClaimRewardsSwitch.IsOn = State.AutoClaimRewards;
        FarmRewardCasesSwitch.IsOn = State.FarmRewardCases;
        ShowNotifyState();
        FarmChannelBox.Text = ChannelName(State.FarmChannel);
        SetThemeSelection(State.ThemeMode);
        SetLanguageSelection(State.Language);
        BrowserPathsText.Text = $"Chromedriver: {Empty(State.ChromedriverPath)}   Extension: {Empty(State.ExtensionPath)}";
        ParallelAccountsSwitch.IsOn = State.ParallelAccounts;
        NotificationsSwitch.IsOn = State.Notifications;
        CloseToTraySwitch.IsOn = State.CloseToTray;
        StartWithWindowsSwitch.IsOn = StartupRegistration.IsEnabled;
        UpdateStatusText.Text = $"Version {UpdateService.CurrentVersion.ToString(3)}";
        ApplyTheme(State.ThemeMode);
        _loading = false;
    }

    private async void Setting_Toggled(object sender, RoutedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        // Hide player and Mini player exclude each other: Mini player used to win silently.
        if (ReferenceEquals(sender, HidePlayerSwitch) && HidePlayerSwitch.IsOn && MiniPlayerSwitch.IsOn)
        {
            _loading = true;
            MiniPlayerSwitch.IsOn = false;
            _loading = false;
        }
        else if (ReferenceEquals(sender, MiniPlayerSwitch) && MiniPlayerSwitch.IsOn && HidePlayerSwitch.IsOn)
        {
            _loading = true;
            HidePlayerSwitch.IsOn = false;
            _loading = false;
        }

        await SaveSettingsAsync();
    }

    private async void FarmChannel_LostFocus(object sender, RoutedEventArgs e)
    {
        if (_loading || ChannelName(State.FarmChannel) == FarmChannelBox.Text.Trim())
        {
            return;
        }

        await SaveSettingsAsync();
    }

    private void FarmChannel_KeyDown(object sender, Microsoft.UI.Xaml.Input.KeyRoutedEventArgs e)
    {
        if (e.Key == Windows.System.VirtualKey.Enter)
        {
            // Moving focus away saves the channel.
            CheckUpdatesButton.Focus(FocusState.Programmatic);
        }
    }

    private static string ChannelName(string url)
    {
        if (string.IsNullOrWhiteSpace(url))
        {
            return "";
        }

        return Uri.TryCreate(url, UriKind.Absolute, out var uri)
            ? uri.AbsolutePath.Trim('/').Split('/').FirstOrDefault() ?? url
            : url;
    }

    private void StartWithWindows_Toggled(object sender, RoutedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        if (!StartupRegistration.SetEnabled(StartWithWindowsSwitch.IsOn))
        {
            _loading = true;
            StartWithWindowsSwitch.IsOn = StartupRegistration.IsEnabled;
            _loading = false;
        }
    }

    private async void CheckUpdates_Click(object sender, RoutedEventArgs e)
    {
        CheckUpdatesButton.IsEnabled = false;
        UpdateStatusText.Text = "Checking for updates...";
        var update = App.MainWindow is null ? null : await App.MainWindow.CheckForUpdatesAsync(userRequested: true);
        UpdateStatusText.Text = update is null
            ? $"Version {UpdateService.CurrentVersion.ToString(3)} is the latest."
            : $"Version {update.Version.ToString(3)} is available. See the banner at the top.";
        CheckUpdatesButton.IsEnabled = true;
    }

    private async void ThemeMode_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        ApplyTheme(SelectedThemeMode());
        await SaveSettingsAsync();
    }

    private async void Language_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        await SaveSettingsAsync();
    }

    private async void StreamQuality_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        await SaveSettingsAsync();
    }

    private void ApplyTheme(string themeMode)
    {
        if (XamlRoot?.Content is FrameworkElement root)
        {
            root.RequestedTheme = themeMode switch
            {
                "light" => ElementTheme.Light,
                "dark" => ElementTheme.Dark,
                _ => ElementTheme.Default
            };
        }
    }

    private void SetThemeSelection(string themeMode)
    {
        foreach (var item in ThemeModeBox.Items.OfType<ComboBoxItem>())
        {
            if ((item.Tag as string) == themeMode)
            {
                ThemeModeBox.SelectedItem = item;
                return;
            }
        }
        ThemeModeBox.SelectedIndex = 2;
    }

    private string SelectedThemeMode()
    {
        return (ThemeModeBox.SelectedItem as ComboBoxItem)?.Tag as string ?? "dark";
    }

    private void SetLanguageSelection(string language)
    {
        foreach (var item in LanguageBox.Items.OfType<ComboBoxItem>())
        {
            if ((item.Tag as string) == language)
            {
                LanguageBox.SelectedItem = item;
                return;
            }
        }
        LanguageBox.SelectedIndex = 0;
    }

    private string SelectedLanguage()
    {
        return (LanguageBox.SelectedItem as ComboBoxItem)?.Tag as string ?? "en";
    }

    private void SetStreamQualitySelection(string quality)
    {
        foreach (var item in StreamQualityBox.Items.OfType<ComboBoxItem>())
        {
            if ((item.Tag as string) == quality)
            {
                StreamQualityBox.SelectedItem = item;
                return;
            }
        }
        StreamQualityBox.SelectedIndex = 0;
    }

    private string SelectedStreamQuality()
    {
        return (StreamQualityBox.SelectedItem as ComboBoxItem)?.Tag as string ?? "160";
    }

    private async void Chromedriver_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFileAsync([".exe"], "Pick chromedriver.exe");
        if (path is null)
        {
            return;
        }

        await SaveSettingsAsync(chromedriverPath: path);
    }

    private async void Extension_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFileAsync([".crx"], "Pick Chrome extension");
        if (path is null)
        {
            return;
        }

        await SaveSettingsAsync(extensionPath: path);
    }

    private async void ManualCheckDrops_Click(object sender, RoutedEventArgs e)
    {
        ManualCheckStatus.Text = "Checking Kick progress...";
        var result = await AppServices.Bridge.SendCommandAsync("sync_progress");
        if (result.HasValue)
        {
            var updated = 0;
            if (result.Value.TryGetProperty("updated", out var updatedElement)
                && updatedElement.ValueKind == System.Text.Json.JsonValueKind.Number)
            {
                updated = updatedElement.GetInt32();
            }
            State.ApplyBackendState(result.Value);
            ManualCheckStatus.Text = $"Updated {updated} drop(s).";
        }
        else
        {
            ManualCheckStatus.Text = "Check failed. See Logging.";
        }
    }

    private async void DeleteFinishedDrops_Click(object sender, RoutedEventArgs e)
    {
        ManualCheckStatus.Text = "Deleting finished drops...";
        var result = await AppServices.Bridge.SendCommandAsync("delete_finished");
        if (result.HasValue)
        {
            var removed = 0;
            if (result.Value.TryGetProperty("removed", out var removedElement)
                && removedElement.ValueKind == System.Text.Json.JsonValueKind.Number)
            {
                removed = removedElement.GetInt32();
            }
            State.ApplyBackendState(result.Value);
            ManualCheckStatus.Text = $"Deleted {removed} finished drop(s).";
        }
        else
        {
            ManualCheckStatus.Text = "Delete failed. See Logging.";
        }
    }

    private async void WhatsNew_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e) =>
        await WhatsNew.ShowAsync(XamlRoot, force: true);

    private void ShowNotifyState()
    {
        var set = new List<string>();
        if (State.DiscordSet) set.Add("Discord");
        if (State.PushoverSet) set.Add("Pushover");
        DiscordWebhookBox.PlaceholderText = State.DiscordHint.Length > 0
            ? $"Saved: .../webhooks/{State.DiscordHint}" : "https://discord.com/api/webhooks/...";
        PushoverUserBox.PlaceholderText = State.PushoverUserHint.Length > 0 ? $"Saved: {State.PushoverUserHint}" : "From pushover.net";
        PushoverTokenBox.PlaceholderText = State.PushoverTokenHint.Length > 0
            ? $"Saved: {State.PushoverTokenHint}" : "Create an application on pushover.net";
        NotifyStatusText.Text = set.Count > 0
            ? $"Saved: {string.Join(" and ", set)}. Keys are not shown again; enter new ones to replace them."
            : "Nothing set yet.";
    }

    private static string? BridgeError(System.Text.Json.JsonElement? result) =>
        result is { } value && value.TryGetProperty("ok", out var ok) && ok.ValueKind == System.Text.Json.JsonValueKind.False
            ? (value.TryGetProperty("error", out var error) ? error.GetString() : "Failed")
            : null;

    private async void NotifySave_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        var webhook = DiscordWebhookBox.Password.Trim();
        var user = PushoverUserBox.Password.Trim();
        var token = PushoverTokenBox.Password.Trim();
        var payload = new Dictionary<string, string>();
        if (webhook.Length > 0) payload["discord_webhook"] = webhook;
        if (user.Length > 0 || token.Length > 0)
        {
            if (user.Length == 0 || token.Length == 0)
            {
                NotifyStatusText.Text = "Enter both the Pushover user key and the application token.";
                return;
            }
            payload["pushover_user"] = user;
            payload["pushover_token"] = token;
        }
        if (payload.Count == 0)
        {
            NotifyStatusText.Text = "Enter a Discord webhook or Pushover keys first.";
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", payload);
        if (BridgeError(result) is { } error)
        {
            NotifyStatusText.Text = error;
            return;
        }
        if (result.HasValue) State.ApplyBackendState(result.Value);
        DiscordWebhookBox.Password = PushoverUserBox.Password = PushoverTokenBox.Password = "";
        ShowNotifyState();
    }

    private async void NotifyTest_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        NotifyStatusText.Text = "Sending...";
        var result = await AppServices.Bridge.SendCommandAsync("test_notification");
        NotifyStatusText.Text = BridgeError(result)
            ?? (result is { } value && value.TryGetProperty("message", out var message) ? message.GetString() : "Sent");
    }

    private async void NotifyClear_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        var result = await AppServices.Bridge.SendCommandAsync("update_settings",
            new { discord_webhook = "", pushover_user = "", pushover_token = "" });
        if (result.HasValue) State.ApplyBackendState(result.Value);
        ShowNotifyState();
    }

    private async Task SaveSettingsAsync(string? chromedriverPath = null, string? extensionPath = null)
    {
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new
        {
            mute = MuteSwitch.IsOn,
            hide_player = HidePlayerSwitch.IsOn,
            mini_player = MiniPlayerSwitch.IsOn,
            force_160p = SelectedStreamQuality() == "160",
            stream_quality = SelectedStreamQuality(),
            auto_start = AutoStartSwitch.IsOn,
            dark_mode = SelectedThemeMode() == "dark",
            theme_mode = SelectedThemeMode(),
            language = SelectedLanguage(),
            chromedriver_path = chromedriverPath ?? State.ChromedriverPath,
            extension_path = extensionPath ?? State.ExtensionPath,
            parallel_accounts = ParallelAccountsSwitch.IsOn,
            notifications = NotificationsSwitch.IsOn,
            close_to_tray = CloseToTraySwitch.IsOn,
            auto_claim_rewards = AutoClaimRewardsSwitch.IsOn,
            farm_reward_cases = FarmRewardCasesSwitch.IsOn,
            farm_channel = FarmChannelBox.Text.Trim()
        });
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
            FarmChannelBox.Text = ChannelName(State.FarmChannel);
            BrowserPathsText.Text = $"Chromedriver: {Empty(State.ChromedriverPath)}   Extension: {Empty(State.ExtensionPath)}";
        }
    }

    private async Task<string?> PickFileAsync(IReadOnlyList<string> extensions, string title)
    {
        var picker = new FileOpenPicker
        {
            SuggestedStartLocation = PickerLocationId.Downloads,
            ViewMode = PickerViewMode.List
        };
        picker.FileTypeFilter.Clear();
        foreach (var extension in extensions)
        {
            picker.FileTypeFilter.Add(extension);
        }

        var hwnd = WindowNative.GetWindowHandle(App.MainWindow);
        InitializeWithWindow.Initialize(picker, hwnd);
        var file = await picker.PickSingleFileAsync();
        return file?.Path;
    }

    private static string Empty(string value)
    {
        return string.IsNullOrWhiteSpace(value) ? "not set" : value;
    }
}
