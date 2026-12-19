using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class SettingsPage : Page
{
    public AppState State => AppServices.State;
    private bool _loading = true;

    /// <summary>The tab open last, so Settings opens where you left it.</summary>
    private static string _lastTab = "general";
    private List<string> _knownGames = [];

    public SettingsPage()
    {
        InitializeComponent();
        ShowTab(_lastTab);
        _ = LoadAsync();
        AppServices.State.PageEvent += State_PageEvent;
        Unloaded += (_, _) => AppServices.State.PageEvent -= State_PageEvent;
    }

    private void State_PageEvent(string type, System.Text.Json.JsonElement data)
    {
        if (type == "twitch_import")
        {
            ShowTwitchImportResult(data);
        }
    }

    // ---- import from the old Twitch miner ------------------------------------------------

    private async void TwitchImport_Click(object sender, RoutedEventArgs e)
    {
        var picker = new FileOpenPicker { SuggestedStartLocation = PickerLocationId.Downloads, ViewMode = PickerViewMode.List };
        picker.FileTypeFilter.Add(".zip");
        InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(App.MainWindow));
        var file = await picker.PickSingleFileAsync();
        if (file is null)
        {
            return;
        }
        TwitchImportButton.IsEnabled = false;
        TwitchImportRing.IsActive = true;
        TwitchImportResult.IsOpen = false;
        var result = await AppServices.Bridge.SendCommandAsync("twitch_import", new { path = file.Path });
        if (result is not { } data || !data.TryGetProperty("ok", out var ok) || ok.ValueKind != System.Text.Json.JsonValueKind.True)
        {
            ShowTwitchImportResult(result ?? default);
        }
        // otherwise the backend sends a twitch_import event when it's done
    }

    private void ShowTwitchImportResult(System.Text.Json.JsonElement data)
    {
        TwitchImportButton.IsEnabled = true;
        TwitchImportRing.IsActive = false;
        var isObject = data.ValueKind == System.Text.Json.JsonValueKind.Object;
        var ok = isObject && data.TryGetProperty("ok", out var flag) && flag.ValueKind == System.Text.Json.JsonValueKind.True;
        string Text(string name) => isObject && data.TryGetProperty(name, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.String ? v.GetString() ?? "" : "";
        TwitchImportResult.Severity = ok ? InfoBarSeverity.Success : InfoBarSeverity.Error;
        TwitchImportResult.Title = ok ? "Imported" : "Import failed";
        TwitchImportResult.Message = !isObject ? "The backend didn't answer." : ok ? Text("text") : Text("error");
        TwitchImportResult.IsOpen = true;
        if (ok)
        {
            _ = AppServices.State.LoadDropHistoryAsync();
        }
    }

    // ---- tabs ---------------------------------------------------------------------------

    private void Tabs_SelectionChanged(SelectorBar sender, SelectorBarSelectionChangedEventArgs args)
    {
        if (sender.SelectedItem?.Tag is string tab)
        {
            ShowTab(tab);
        }
    }

    /// <summary>The sub-tab open last per site, like the Docker page's #settings/kick/player.</summary>
    private static readonly Dictionary<string, string> _lastSub = new() { ["kick"] = "kick/queue", ["twitch"] = "twitch/points" };

    private void SubTab_Click(object sender, RoutedEventArgs e)
    {
        if (sender is ToggleButton { Tag: string tab })
        {
            ShowTab(tab);
        }
    }

    /// <summary>Opens a tab: "general", "notifications", a site ("kick" opens its last sub-tab) or a sub-tab ("kick/player").
    /// The old names "queue" and "player" open Kick's.</summary>
    private void ShowTab(string tab)
    {
        tab = tab switch { "queue" => "kick/queue", "player" => "kick/player", "twitch" => _lastSub["twitch"], "kick" => _lastSub["kick"], _ => tab };
        var site = tab.Split('/')[0];
        if (tab.Contains('/'))
        {
            _lastSub[site] = tab;
        }
        _lastTab = tab;
        foreach (var item in TabsBar.Items)
        {
            if ((item.Tag as string) == site && !item.IsSelected)
            {
                item.IsSelected = true;
            }
        }
        KickSubTabs.Visibility = site == "kick" ? Visibility.Visible : Visibility.Collapsed;
        TwitchSubTabs.Visibility = site == "twitch" ? Visibility.Visible : Visibility.Collapsed;
        foreach (var button in new[] { KickQueueTab, KickPlayerTab, TwitchPointsTab, TwitchDropsTab })
        {
            button.IsChecked = (string)button.Tag == tab;
        }
        GeneralPanel.Visibility = tab == "general" ? Visibility.Visible : Visibility.Collapsed;
        QueuePanel.Visibility = tab == "kick/queue" ? Visibility.Visible : Visibility.Collapsed;
        PlayerPanel.Visibility = tab == "kick/player" ? Visibility.Visible : Visibility.Collapsed;
        TwitchPanel.Visibility = tab == "twitch/points" ? Visibility.Visible : Visibility.Collapsed;
        TwitchDropsPanel.Visibility = tab == "twitch/drops" ? Visibility.Visible : Visibility.Collapsed;
        NotificationsPanel.Visibility = tab == "notifications" ? Visibility.Visible : Visibility.Collapsed;
        if (tab == "twitch/points")
        {
            _ = LoadTwitchSwitchesAsync();
        }
        if (tab == "twitch/drops")
        {
            ShowDropsMode();
        }
        if (tab == "general" && _knownGames.Count == 0)
        {
            _ = LoadGameNamesAsync();
        }
    }

    // ---- Twitch drops: which channels count -----------------------------------------------------

    private bool _fillingMode;

    private void ShowDropsMode()
    {
        _fillingMode = true;
        TwitchDropsModeBox.SelectedItem = TwitchDropsModeBox.Items.OfType<ComboBoxItem>().FirstOrDefault(i => (string)i.Tag == State.TwitchDropsMode)
            ?? TwitchDropsModeBox.Items[2];
        _fillingMode = false;
        ShowDropsModeNote();
    }

    private void ShowDropsModeNote()
    {
        TwitchDropsModeNote.Text = ((TwitchDropsModeBox.SelectedItem as ComboBoxItem)?.Tag as string) switch
        {
            "off" => "No Twitch drops are farmed.",
            "followed" => "Drops only count on channels you follow that stream the game. Campaigns you Add on Browse drops may still use the top stream.",
            "auto" => "A channel you follow comes first. Campaigns you Add and games on your games list (General) use the top stream when none of yours is live. When none of those can run, the next campaign in your Twitch order on the Main menu runs on the top stream.",
            "all" => "A channel you follow comes first, otherwise the top stream with drops, for every Twitch campaign.",
            _ => "",
        };
    }

    private async void TwitchDropsMode_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        ShowDropsModeNote();
        if (_fillingMode || TwitchDropsModeBox.SelectedItem is not ComboBoxItem { Tag: string mode })
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new Dictionary<string, object> { ["twitch_drops_mode"] = mode });
        if (result.HasValue) State.ApplyBackendState(result.Value);
        _ = State.LoadTwitchDropsAsync();
    }

    // ---- notifications: per site and combining --------------------------------------------------

    private bool _fillingNotify;

    private void ShowNotifySites()
    {
        _fillingNotify = true;
        NotifyKickSwitch.IsOn = State.NotifyKick;
        NotifyTwitchSwitch.IsOn = State.NotifyTwitch;
        NotifyBatchBox.SelectedItem = NotifyBatchBox.Items.OfType<ComboBoxItem>().FirstOrDefault(i => (string)i.Tag == State.NotifyBatchSeconds.ToString())
            ?? NotifyBatchBox.Items[1];
        _fillingNotify = false;
    }

    private async void NotifySite_Toggled(object sender, RoutedEventArgs e)
    {
        if (_fillingNotify || sender is not ToggleSwitch { Tag: string key } toggle)
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new Dictionary<string, object> { [key] = toggle.IsOn });
        if (result.HasValue) State.ApplyBackendState(result.Value);
    }

    private async void NotifyBatch_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_fillingNotify || NotifyBatchBox.SelectedItem is not ComboBoxItem { Tag: string seconds })
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new Dictionary<string, object> { ["notify_batch_seconds"] = int.Parse(seconds) });
        if (result.HasValue) State.ApplyBackendState(result.Value);
    }

    // ---- notifications: what goes where ---------------------------------------------------

    private static readonly (string Key, string Label)[] Channels = [("app", "Windows"), ("discord", "Discord"), ("pushover", "Pushover")];

    private void BuildNotifyGrid()
    {
        NotifyGrid.Children.Clear();
        NotifyGrid.RowDefinitions.Clear();
        NotifyGrid.ColumnDefinitions.Clear();
        NotifyGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        foreach (var _ in Channels)
        {
            NotifyGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(96) });
        }

        var configured = new Dictionary<string, bool> { ["app"] = true, ["discord"] = State.DiscordSet, ["pushover"] = State.PushoverSet };
        NotifyGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        AddCell(new TextBlock { Text = "Event", FontWeight = Microsoft.UI.Text.FontWeights.SemiBold }, 0, 0);
        for (var c = 0; c < Channels.Length; c++)
        {
            var header = new TextBlock
            {
                Text = configured[Channels[c].Key] ? Channels[c].Label : $"{Channels[c].Label} (not set)",
                FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
                HorizontalAlignment = HorizontalAlignment.Center,
                TextWrapping = TextWrapping.Wrap,
                TextAlignment = TextAlignment.Center,
            };
            AddCell(header, 0, c + 1);
        }

        var row = 1;
        foreach (var (eventKey, label) in State.NotifyEventNames)
        {
            NotifyGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            AddCell(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center, TextWrapping = TextWrapping.WrapWholeWords }, row, 0);
            for (var c = 0; c < Channels.Length; c++)
            {
                var channel = Channels[c].Key;
                var box = new CheckBox
                {
                    IsChecked = State.NotifyWanted(eventKey, channel),
                    MinWidth = 0,
                    HorizontalAlignment = HorizontalAlignment.Center,
                };
                Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(box, $"{label}: {Channels[c].Label}");
                box.Click += async (_, _) => await SetRouteAsync(eventKey, channel, box.IsChecked == true);
                AddCell(box, row, c + 1);
            }
            row++;
        }
    }

    private void AddCell(FrameworkElement element, int row, int column)
    {
        Grid.SetRow(element, row);
        Grid.SetColumn(element, column);
        NotifyGrid.Children.Add(element);
    }

    private async Task SetRouteAsync(string eventKey, string channel, bool on)
    {
        var routes = new Dictionary<string, Dictionary<string, bool>> { [eventKey] = new() { [channel] = on } };
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new Dictionary<string, object> { ["notify_events"] = routes });
        if (result.HasValue) State.ApplyBackendState(result.Value);
    }

    // ---- add drops automatically ------------------------------------------------------------

    private void ShowAutoAdd()
    {
        AutoGamesPanel.Children.Clear();
        foreach (var game in State.AutoAddGames)
        {
            var remove = new Button
            {
                Content = new StackPanel
                {
                    Orientation = Orientation.Horizontal,
                    Spacing = 8,
                    Children = { new TextBlock { Text = game }, new FontIcon { Glyph = "\uE711", FontSize = 10 } },
                },
                Margin = new Thickness(0, 0, 6, 4),
                Padding = new Thickness(12, 4, 10, 4),
                CornerRadius = new CornerRadius(14),
            };
            ToolTipService.SetToolTip(remove, $"Stop adding {game} drops");
            remove.Click += async (_, _) => await SaveAutoGamesAsync(State.AutoAddGames.Where(g => g != game).ToList());
            AutoGamesPanel.Children.Add(remove);
        }
        AutoGamesEmpty.Visibility = State.AutoAddGames.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

        var wasLoading = _loading;
        _loading = true;
        AutoAccountBox.Items.Clear();
        AutoAccountBox.Items.Add(new ComboBoxItem { Content = "First account", Tag = "" });
        foreach (var account in State.Accounts)
        {
            AutoAccountBox.Items.Add(new ComboBoxItem { Content = account.Name, Tag = account.Id });
        }
        AutoAccountBox.SelectedItem = AutoAccountBox.Items.OfType<ComboBoxItem>()
            .FirstOrDefault(i => (i.Tag as string) == State.AutoAddAccount) ?? AutoAccountBox.Items[0];
        _loading = wasLoading;
    }

    private async Task LoadGameNamesAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("cached_drops");
        if (result is { } value && value.TryGetProperty("campaigns", out var campaigns) && campaigns.ValueKind == System.Text.Json.JsonValueKind.Array)
        {
            _knownGames = campaigns.EnumerateArray()
                .Select(c => c.ValueKind == System.Text.Json.JsonValueKind.Object && c.TryGetProperty("game", out var g)
                    && g.ValueKind == System.Text.Json.JsonValueKind.String ? g.GetString() ?? "" : "")
                .Where(g => g.Length > 0)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .OrderBy(g => g, StringComparer.OrdinalIgnoreCase)
                .ToList();
        }
    }

    private void AutoGame_TextChanged(AutoSuggestBox sender, AutoSuggestBoxTextChangedEventArgs args)
    {
        if (args.Reason != AutoSuggestionBoxTextChangeReason.UserInput)
        {
            return;
        }
        var text = sender.Text.Trim();
        sender.ItemsSource = text.Length == 0
            ? _knownGames
            : _knownGames.Where(g => g.Contains(text, StringComparison.OrdinalIgnoreCase)).ToList();
    }

    private async void AutoGame_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args) =>
        await AddAutoGameAsync(args.ChosenSuggestion as string ?? sender.Text);

    private async void AutoGameAdd_Click(object sender, RoutedEventArgs e) => await AddAutoGameAsync(AutoGameBox.Text);

    private async Task AddAutoGameAsync(string game)
    {
        game = (game ?? "").Trim();
        if (game.Length == 0)
        {
            return;
        }
        if (!State.AutoAddGames.Any(g => string.Equals(g, game, StringComparison.OrdinalIgnoreCase)))
        {
            await SaveAutoGamesAsync([.. State.AutoAddGames, game]);
        }
        AutoGameBox.Text = "";
    }

    private async Task SaveAutoGamesAsync(List<string> games)
    {
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new { auto_add_games = games });
        if (result.HasValue) State.ApplyBackendState(result.Value);
        ShowAutoAdd();
    }

    private async void AutoAccount_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading || AutoAccountBox.SelectedItem is not ComboBoxItem item)
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", new { auto_add_account = item.Tag as string ?? "" });
        if (result.HasValue) State.ApplyBackendState(result.Value);
    }

    // ---- export and import ----------------------------------------------------------------------

    private async void Export_Click(object sender, RoutedEventArgs e)
    {
        var picker = new FileSavePicker
        {
            SuggestedStartLocation = PickerLocationId.DocumentsLibrary,
            SuggestedFileName = $"streamdrop-miner-export-{DateTime.Now:yyyy-MM-dd}",
        };
        picker.FileTypeChoices.Add("StreamDrop Miner export", [".json"]);
        InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(App.MainWindow));
        var file = await picker.PickSaveFileAsync();
        if (file is null)
        {
            return;
        }

        var result = await AppServices.Bridge.SendCommandAsync("export_data");
        if (result is not { } value || !value.TryGetProperty("data", out var data))
        {
            TransferStatusText.Text = BridgeError(result) ?? "Export failed. See Logging.";
            return;
        }
        var json = System.Text.Json.JsonSerializer.Serialize(data, new System.Text.Json.JsonSerializerOptions { WriteIndented = true });
        await Windows.Storage.FileIO.WriteTextAsync(file, json);
        var summary = value.TryGetProperty("summary", out var s) ? s.GetString() : "Exported";
        TransferStatusText.Text = $"{summary} to {file.Name}. Keep it private: it holds your Kick sign-in.";
    }

    private async void Import_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFileAsync([".json"], "Pick an export");
        if (path is null)
        {
            return;
        }

        var confirm = new ContentDialog
        {
            XamlRoot = XamlRoot,
            Title = "Import this file?",
            Content = "Accounts and drops you already have stay. New ones are added, and the file's saved Kick logins replace older ones for the same account.",
            PrimaryButtonText = "Import",
            CloseButtonText = "Cancel",
            DefaultButton = ContentDialogButton.Primary,
        };
        if (await confirm.ShowThemedAsync() != ContentDialogResult.Primary)
        {
            return;
        }

        var text = await File.ReadAllTextAsync(path);
        var result = await AppServices.Bridge.SendCommandAsync("import_data", new { data = text });
        if (BridgeError(result) is { } error)
        {
            TransferStatusText.Text = error;
            return;
        }
        if (result is { } value)
        {
            State.ApplyBackendState(value);
            int Count(string name) => value.TryGetProperty(name, out var n) && n.ValueKind == System.Text.Json.JsonValueKind.Number ? n.GetInt32() : 0;
            TransferStatusText.Text = $"Imported {Count("imported_accounts")} account(s), {Count("imported_items")} drop(s) and {Count("imported_settings")} setting(s).";
        }
        await LoadAsync();
    }

    private async Task LoadAsync()
    {
        _loading = true;
        await State.RefreshFromBridgeAsync();
        LightModeSwitch.IsOn = State.LightMode;
        MuteSwitch.IsOn = State.Mute;
        HidePlayerSwitch.IsOn = State.HidePlayer;
        MiniPlayerSwitch.IsOn = State.MiniPlayer;
        SetStreamQualitySelection(State.StreamQuality);
        AutoStartSwitch.IsOn = State.AutoStart;
        AutoClaimRewardsSwitch.IsOn = State.AutoClaimRewards;
        FarmRewardCasesSwitch.IsOn = State.FarmRewardCases;
        ShowNotifyState();
        ShowAutoAdd();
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

    private ToggleSwitch[] TwitchSwitches => [TwitchPointsSwitch, TwitchChestsSwitch, TwitchRaidsSwitch, TwitchStreaksSwitch, TwitchChatSwitch];
    private ToggleSwitch[] TwitchPointSwitches => [TwitchChestsSwitch, TwitchRaidsSwitch, TwitchStreaksSwitch, TwitchChatSwitch];
    private bool _fillingTwitch;

    private async Task LoadTwitchSwitchesAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("state");
        if (result is not { } data || !data.TryGetProperty("settings", out var settings))
        {
            return;
        }
        _fillingTwitch = true;
        foreach (var toggle in TwitchSwitches)
        {
            toggle.IsOn = !settings.TryGetProperty((string)toggle.Tag, out var value) || value.ValueKind != System.Text.Json.JsonValueKind.False;
        }
        _fillingTwitch = false;
        UpdateTwitchSwitches();
    }

    private void UpdateTwitchSwitches()
    {
        foreach (var toggle in TwitchPointSwitches)
        {
            toggle.IsEnabled = TwitchPointsSwitch.IsOn;
        }
    }

    private async void TwitchSwitch_Toggled(object sender, RoutedEventArgs e)
    {
        UpdateTwitchSwitches();
        if (_fillingTwitch || sender is not ToggleSwitch toggle || toggle.Tag is not string key)
        {
            return;
        }
        await AppServices.Bridge.SendCommandAsync("update_settings", new Dictionary<string, object> { [key] = toggle.IsOn });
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
        BuildNotifyGrid();
        ShowNotifySites();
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
            light_mode = LightModeSwitch.IsOn,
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
