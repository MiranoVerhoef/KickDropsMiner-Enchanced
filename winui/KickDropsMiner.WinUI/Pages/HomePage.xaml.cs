using Microsoft.UI.Xaml.Controls;
using KickDropsMiner_WinUI.Services;
using KickDropsMiner_WinUI.Models;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class HomePage : Page
{
    public AppState State => AppServices.State;
    public string StatusText => State.StatusText;

    public HomePage()
    {
        InitializeComponent();
        DataContext = State;
        Loaded += (_, _) => { ApplyCardTheme(); LayoutQueues(); };
        ActualThemeChanged += (_, _) => ApplyCardTheme();
        SizeChanged += (_, _) => LayoutQueues();
        State.PropertyChanged += (_, e) => { if (e.PropertyName == nameof(AppState.HasTwitch)) LayoutQueues(); };
        _ = State.RefreshFromBridgeAsync();
    }

    private void ApplyCardTheme()
    {
        DropItem.DarkTheme = ActualTheme == Microsoft.UI.Xaml.ElementTheme.Dark;
        foreach (var drop in State.Drops)
        {
            drop.RefreshTheme();
        }
    }

    /// <summary>Kick and Twitch queues side by side; stacked when the window is narrow or Twitch isn't used.</summary>
    private void LayoutQueues()
    {
        var sideBySide = ActualWidth >= 1000 && State.HasTwitch;
        TwitchColumn.Width = sideBySide ? new Microsoft.UI.Xaml.GridLength(1, Microsoft.UI.Xaml.GridUnitType.Star) : new Microsoft.UI.Xaml.GridLength(0);
        Microsoft.UI.Xaml.Controls.Grid.SetColumn(TwitchQueue, sideBySide ? 1 : 0);
        Microsoft.UI.Xaml.Controls.Grid.SetRow(TwitchQueue, sideBySide ? 0 : 1);
        Queues.ColumnSpacing = sideBySide ? 14 : 0;
    }

    /// <summary>Gently pulses the coloured dot on a "Now watching" card.</summary>
    private void PulseDot_Loaded(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Microsoft.UI.Xaml.Shapes.Ellipse dot)
        {
            return;
        }

        var animation = new Microsoft.UI.Xaml.Media.Animation.DoubleAnimation
        {
            From = 1.0,
            To = 0.3,
            Duration = new Microsoft.UI.Xaml.Duration(TimeSpan.FromMilliseconds(900)),
            AutoReverse = true,
            RepeatBehavior = Microsoft.UI.Xaml.Media.Animation.RepeatBehavior.Forever
        };
        Microsoft.UI.Xaml.Media.Animation.Storyboard.SetTarget(animation, dot);
        Microsoft.UI.Xaml.Media.Animation.Storyboard.SetTargetProperty(animation, "Opacity");
        var storyboard = new Microsoft.UI.Xaml.Media.Animation.Storyboard();
        storyboard.Children.Add(animation);
        storyboard.Begin();
    }

    private async void AddLink_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        await ShowManualLinkDialogAsync(null);
    }

    private async Task ShowManualLinkDialogAsync(DropItem? item)
    {
        var urlBox = new TextBox { PlaceholderText = "https://kick.com/channel or twitch.tv/channel" };
        var targetMode = new ComboBox
        {
            Header = "Target handling",
            ItemsSource = new[] { "Manual", "Timed Based" },
            SelectedIndex = 0
        };
        var minutesBox = new NumberBox
        {
            Header = "Online time minutes",
            Minimum = 0,
            Value = 0,
            SpinButtonPlacementMode = NumberBoxSpinButtonPlacementMode.Compact
        };
        var accountBox = new ComboBox
        {
            Header = "Account",
            ItemsSource = State.Accounts.ToArray(),
            DisplayMemberPath = "Name",
            SelectedIndex = State.Accounts.Count > 0 ? 0 : -1
        };
        if (item is not null)
        {
            urlBox.Text = item.Url;
            if (item.TargetSeconds > 0)
            {
                targetMode.SelectedIndex = 1;
                minutesBox.Value = Math.Max(0, item.TargetSeconds / 60);
            }

            var accounts = State.Accounts.ToArray();
            accountBox.ItemsSource = accounts;
            var accountIndex = Array.FindIndex(accounts, account => account.Id == item.AccountId);
            accountBox.SelectedIndex = accountIndex >= 0 ? accountIndex : (accounts.Length > 0 ? 0 : -1);
        }
        targetMode.SelectionChanged += (_, _) =>
        {
            minutesBox.IsEnabled = (targetMode.SelectedItem as string) == "Timed Based";
        };
        minutesBox.IsEnabled = (targetMode.SelectedItem as string) == "Timed Based";

        // A twitch.tv address watches that channel in a Twitch slot: then the Twitch account is asked, not the Kick one.
        var twitchLogins = State.TwitchLogins.ToArray();
        var twitchBox = new ComboBox
        {
            Header = "Twitch account",
            ItemsSource = twitchLogins,
            SelectedIndex = twitchLogins.Length > 0 ? 0 : -1,
        };
        void SiteChanged()
        {
            var twitch = IsTwitchLink(urlBox.Text);
            accountBox.Visibility = twitch ? Microsoft.UI.Xaml.Visibility.Collapsed : Microsoft.UI.Xaml.Visibility.Visible;
            twitchBox.Visibility = twitch && twitchLogins.Length > 1 ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;
        }
        urlBox.TextChanged += (_, _) => SiteChanged();
        SiteChanged();

        var panel = new StackPanel { Spacing = 12 };
        panel.Children.Add(urlBox);
        panel.Children.Add(targetMode);
        panel.Children.Add(minutesBox);
        panel.Children.Add(accountBox);
        panel.Children.Add(twitchBox);

        var dialog = new ContentDialog
        {
            Title = item is null ? "Add stream link" : "Edit stream link",
            Content = panel,
            PrimaryButtonText = item is null ? "Add" : "Save",
            CloseButtonText = "Cancel",
            XamlRoot = XamlRoot
        };

        if (await dialog.ShowThemedAsync() == ContentDialogResult.Primary && !string.IsNullOrWhiteSpace(urlBox.Text))
        {
            var minutes = (targetMode.SelectedItem as string) == "Timed Based"
                ? (int)Math.Max(0, minutesBox.Value)
                : 0;
            var account = accountBox.SelectedItem as AccountItem;
            var command = item is null ? "add_manual" : "edit_manual";
            object payload = item is null
                ? (object)new
                {
                    url = urlBox.Text.Trim(),
                    minutes,
                    account_id = account?.Id,
                    twitch_account = twitchBox.SelectedItem as string,
                }
                : new
                {
                    item_id = item.Id,
                    index = item.Index,
                    url = urlBox.Text.Trim(),
                    minutes,
                    account_id = account?.Id
                };
            var result = await AppServices.Bridge.SendCommandAsync(command, payload);
            if (result.HasValue)
            {
                State.ApplyBackendState(result.Value);
            }
        }
    }

    private static bool IsTwitchLink(string text) =>
        System.Text.RegularExpressions.Regex.IsMatch(text.Trim(), @"^(?:https?://)?(?:www\.|m\.)?twitch\.tv/[A-Za-z0-9_]{2,25}/?$",
            System.Text.RegularExpressions.RegexOptions.IgnoreCase);

    private async void Refresh_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        await State.RefreshFromBridgeAsync();
    }

    private async void StartQueue_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        State.TwitchQueueNow(true);
        var result = await AppServices.Bridge.SendCommandAsync("start_queue");
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
        Bindings.Update();
    }

    private async void StopQueue_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        State.TwitchQueueNow(false);
        var result = await AppServices.Bridge.SendCommandAsync("stop_queue");
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
        Bindings.Update();
    }

    private async void SkipCreator_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        // With parallel accounts several streams run at once: skip the selected one.
        var result = DropList.SelectedItem is DropItem selected && !string.IsNullOrEmpty(selected.Id)
            ? await AppServices.Bridge.SendCommandAsync("skip_creator", new { item_id = selected.Id })
            : await AppServices.Bridge.SendCommandAsync("skip_creator");
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
    }

    private async void EditRow_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is Button { Tag: string id } && State.Drops.FirstOrDefault(d => d.Id == id) is { IsManualLink: true } item)
        {
            await ShowManualLinkDialogAsync(item);
        }
    }

    private async void MoveUp_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e) => await MoveAsync(sender, "up");

    private async void MoveDown_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e) => await MoveAsync(sender, "down");

    private async Task MoveAsync(object sender, string direction)
    {
        if (sender is not Button { Tag: string itemId } || string.IsNullOrWhiteSpace(itemId))
        {
            return;
        }

        var result = await AppServices.Bridge.SendCommandAsync("move_item", new { item_id = itemId, direction });
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
    }

    private async void RemoveRow_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button { Tag: string id } || State.Drops.FirstOrDefault(d => d.Id == id) is not { } item)
        {
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("remove", new { item_id = item.Id, index = item.Index });
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
    }

    // ---- the Twitch column ----

    private async void TwitchUp_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e) => await MoveTwitchAsync(sender, -1);

    private async void TwitchDown_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e) => await MoveTwitchAsync(sender, 1);

    /// <summary>The arrows change the Twitch order (twitch_drop_order), like on the Docker page.</summary>
    private async Task MoveTwitchAsync(object sender, int step)
    {
        if (sender is not Button { Tag: string id })
        {
            return;
        }
        var list = State.TwitchQueueRows.Where(r => r.Kind == "campaign" && r.Position >= 0).OrderBy(r => r.Position).Select(r => r.Id).ToList();
        // campaigns folded away keep their place after the shown ones
        foreach (var other in State.TwitchDropOrder.Where(x => !list.Contains(x)))
        {
            list.Add(other);
        }
        var at = list.IndexOf(id);
        var to = at + step;
        if (at < 0 || to < 0 || to >= list.Count)
        {
            return;
        }
        (list[at], list[to]) = (list[to], list[at]);
        await SaveTwitchAsync(new Dictionary<string, object> { ["twitch_drop_order"] = list });
    }

    private async void TwitchRemove_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button { Tag: TwitchQueueRow row })
        {
            return;
        }
        if (row.Kind == "manual")
        {
            var result = await AppServices.Bridge.SendCommandAsync("remove_twitch_link", new { id = row.Id });
            if (result.HasValue)
            {
                State.ApplyBackendState(result.Value);
            }
            return;
        }
        await SaveTwitchAsync(new Dictionary<string, object>
        {
            ["twitch_added_drops"] = State.TwitchAddedDrops.Where(x => x != row.Id).ToList(),
            ["twitch_drop_order"] = State.TwitchDropOrder.Where(x => x != row.Id).ToList(),
        });
    }

    private async Task SaveTwitchAsync(Dictionary<string, object> settings)
    {
        var result = await AppServices.Bridge.SendCommandAsync("update_settings", settings);
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
        // the miner ranks the campaigns again; the new order comes with the next list
        await Task.Delay(1500);
        await State.LoadTwitchDropsAsync();
    }

    private void TwitchShowAll_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        State.ShowAllTwitch = !State.ShowAllTwitch;
        State.RebuildTwitch();
    }
}
