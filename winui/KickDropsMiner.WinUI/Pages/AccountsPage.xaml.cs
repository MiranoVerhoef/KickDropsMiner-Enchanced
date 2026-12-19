using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class AccountsPage : Page
{
    public AppState State => AppServices.State;

    public AccountsPage()
    {
        InitializeComponent();
        _ = State.RefreshFromBridgeAsync();
    }

    private async void CheckLogins_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        CheckLoginsButton.IsEnabled = false;
        try
        {
            var result = await AppServices.Bridge.SendCommandAsync("check_accounts");
            if (result.HasValue)
            {
                State.ApplyBackendState(result.Value);
            }
        }
        finally
        {
            CheckLoginsButton.IsEnabled = true;
        }
    }

    // ---- Twitch: a code to enter at twitch.tv/activate ----------------------------------------

    private async void TwitchSignIn_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        var start = await AppServices.Bridge.SendCommandAsync("twitch_login_start");
        if (start is not { } data || !data.TryGetProperty("ok", out var ok) || ok.ValueKind != System.Text.Json.JsonValueKind.True)
        {
            var error = start is { } d && d.TryGetProperty("error", out var err) ? err.GetString() : "The backend didn't answer.";
            await new ContentDialog { Title = "Twitch sign-in", Content = error, CloseButtonText = "OK", XamlRoot = XamlRoot }.ShowThemedAsync();
            return;
        }
        var loginId = data.GetProperty("login_id").GetString() ?? "";
        var code = data.GetProperty("user_code").GetString() ?? "";
        var url = data.GetProperty("verification_uri").GetString() ?? "https://www.twitch.tv/activate";

        var status = new TextBlock { Text = "Waiting for you to enter the code...", Opacity = 0.7, TextWrapping = Microsoft.UI.Xaml.TextWrapping.Wrap };
        var ring = new ProgressRing { IsActive = true, Width = 18, Height = 18 };
        var copy = new Button { Content = "Copy code" };
        copy.Click += (_, _) =>
        {
            var package = new Windows.ApplicationModel.DataTransfer.DataPackage();
            package.SetText(code);
            Windows.ApplicationModel.DataTransfer.Clipboard.SetContent(package);
        };
        var open = new HyperlinkButton { Content = "Open twitch.tv/activate", NavigateUri = new Uri(url) };
        var dialog = new ContentDialog
        {
            Title = "Add a Twitch account",
            Content = new StackPanel
            {
                Spacing = 12,
                Children =
                {
                    new TextBlock { Text = "Open twitch.tv/activate, sign in with the account you want to add and enter this code:", TextWrapping = Microsoft.UI.Xaml.TextWrapping.Wrap },
                    new TextBlock { Text = code, FontSize = 32, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, CharacterSpacing = 200, IsTextSelectionEnabled = true },
                    new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Children = { open, copy } },
                    new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, Children = { ring, status } },
                }
            },
            CloseButtonText = "Cancel",
            XamlRoot = XamlRoot
        };
        var done = false;
        void OnEvent(string type, System.Text.Json.JsonElement ev)
        {
            if (type != "twitch_login" || !ev.TryGetProperty("login_id", out var id) || id.GetString() != loginId)
            {
                return;
            }
            DispatcherQueue.TryEnqueue(() =>
            {
                ring.IsActive = false;
                if (ev.TryGetProperty("ok", out var good) && good.ValueKind == System.Text.Json.JsonValueKind.True)
                {
                    done = true;
                    dialog.Hide();
                }
                else
                {
                    status.Text = ev.TryGetProperty("error", out var err) ? err.GetString() ?? "Sign-in failed." : "Sign-in failed.";
                    status.Opacity = 1;
                }
            });
        }
        State.PageEvent += OnEvent;
        try
        {
            await dialog.ShowThemedAsync();
        }
        finally
        {
            State.PageEvent -= OnEvent;
        }
        if (!done)
        {
            await AppServices.Bridge.SendCommandAsync("twitch_login_cancel", new { login_id = loginId });
        }
        await State.RefreshFromBridgeAsync();
    }

    private async void AddAccount_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        await RunLoginFlowAsync(null);
    }

    private async void LoginAccount_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is Button button && button.Tag is string accountId && !string.IsNullOrWhiteSpace(accountId))
        {
            await RunLoginFlowAsync(accountId);
        }
    }

    private async void RenameAccount_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button button || button.Tag is not string accountId || string.IsNullOrWhiteSpace(accountId))
        {
            return;
        }

        var account = State.AllAccounts.FirstOrDefault(a => a.Id == accountId);
        var twitch = account?.IsTwitch == true;
        var handle = twitch ? account!.Login : account?.KickUsername ?? "";
        var nameBox = new TextBox
        {
            Header = "Name shown in the app",
            Text = account?.Name ?? "",
            PlaceholderText = string.IsNullOrEmpty(handle) ? "Account name" : handle
        };
        nameBox.SelectAll();
        var dialog = new ContentDialog
        {
            Title = "Rename account",
            Content = new StackPanel
            {
                Spacing = 8,
                Children =
                {
                    nameBox,
                    new TextBlock
                    {
                        Text = string.IsNullOrWhiteSpace(handle)
                            ? "Only changes the name in this app."
                            : $"Only changes the name in this app; the {(twitch ? "Twitch" : "Kick")} account stays @{handle}.",
                        TextWrapping = Microsoft.UI.Xaml.TextWrapping.Wrap,
                        Opacity = 0.7
                    }
                }
            },
            PrimaryButtonText = "Save",
            CloseButtonText = "Cancel",
            DefaultButton = ContentDialogButton.Primary,
            XamlRoot = XamlRoot
        };
        if (await dialog.ShowThemedAsync() != ContentDialogResult.Primary || string.IsNullOrWhiteSpace(nameBox.Text))
        {
            return;
        }

        var result = twitch
            ? await AppServices.Bridge.SendCommandAsync("twitch_rename_account", new { login = handle, name = nameBox.Text.Trim() })
            : await AppServices.Bridge.SendCommandAsync("rename_account", new { account_id = accountId, name = nameBox.Text.Trim() });
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
    }

    private async void RemoveAccount_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button button || button.Tag is not string accountId || string.IsNullOrWhiteSpace(accountId))
        {
            return;
        }

        var twitch = State.AllAccounts.FirstOrDefault(a => a.Id == accountId && a.IsTwitch);
        var dialog = new ContentDialog
        {
            Title = "Remove account?",
            Content = twitch is not null
                ? "This signs the account out of Twitch here and stops its channel points. Its points history stays."
                : "This removes the account and all drops bound to it.",
            PrimaryButtonText = "Remove",
            CloseButtonText = "Cancel",
            XamlRoot = XamlRoot
        };

        if (await dialog.ShowThemedAsync() != ContentDialogResult.Primary)
        {
            return;
        }

        var result = twitch is not null
            ? await AppServices.Bridge.SendCommandAsync("twitch_remove_account", new { login = twitch.Login })
            : await AppServices.Bridge.SendCommandAsync("remove_account", new { account_id = accountId });
        if (result.HasValue)
        {
            State.ApplyBackendState(result.Value);
        }
    }

    private async Task RunLoginFlowAsync(string? accountId)
    {
        var start = await AppServices.Bridge.SendCommandAsync("start_login", new { account_id = accountId });
        string? startError = null;
        if (!start.HasValue || IsError(start.Value, out startError))
        {
            await ShowMessageAsync("Login failed", startError ?? "Could not start Chrome.");
            return;
        }

        var loginId = accountId;
        if (start.Value.TryGetProperty("login_id", out var loginElement)
            && loginElement.ValueKind == System.Text.Json.JsonValueKind.String)
        {
            loginId = loginElement.GetString();
        }

        var dialog = new ContentDialog
        {
            Title = "Please sign in",
            Content = "Sign in to Kick in the Chrome window, then click Save cookies.",
            PrimaryButtonText = "Save cookies",
            CloseButtonText = "Cancel",
            XamlRoot = XamlRoot
        };

        if (await dialog.ShowThemedAsync() != ContentDialogResult.Primary)
        {
            await AppServices.Bridge.SendCommandAsync("cancel_login", new { login_id = loginId, account_id = accountId });
            return;
        }

        var finish = await AppServices.Bridge.SendCommandAsync("finish_login", new
        {
            login_id = loginId,
            account_id = accountId
        });
        if (finish.HasValue && IsNeedsName(finish.Value))
        {
            var fallbackName = await AskAccountNameAsync();
            if (!string.IsNullOrWhiteSpace(fallbackName))
            {
                finish = await AppServices.Bridge.SendCommandAsync("finish_login", new
                {
                    login_id = loginId,
                    account_id = accountId,
                    account_name = fallbackName
                });
            }
        }

        string? finishError = null;
        if (!finish.HasValue || IsError(finish.Value, out finishError))
        {
            await ShowMessageAsync("Login failed", finishError ?? "Could not save cookies.");
            return;
        }

        State.ApplyBackendState(finish.Value);
    }

    private async Task<string?> AskAccountNameAsync()
    {
        var nameBox = new TextBox { Header = "Account name", PlaceholderText = "Kick username" };
        var dialog = new ContentDialog
        {
            Title = "Name this Kick account",
            Content = nameBox,
            PrimaryButtonText = "Save",
            CloseButtonText = "Cancel",
            XamlRoot = XamlRoot
        };
        return await dialog.ShowThemedAsync() == ContentDialogResult.Primary ? nameBox.Text.Trim() : null;
    }

    private async Task ShowMessageAsync(string title, string message)
    {
        var dialog = new ContentDialog
        {
            Title = title,
            Content = message,
            CloseButtonText = "OK",
            XamlRoot = XamlRoot
        };
        await dialog.ShowThemedAsync();
    }

    private static bool IsNeedsName(System.Text.Json.JsonElement element)
    {
        return element.TryGetProperty("needs_name", out var needsName)
            && needsName.ValueKind == System.Text.Json.JsonValueKind.True;
    }

    private static bool IsError(System.Text.Json.JsonElement element, out string? error)
    {
        error = null;
        if (element.TryGetProperty("ok", out var ok) && ok.ValueKind is System.Text.Json.JsonValueKind.True)
        {
            return false;
        }

        if (element.TryGetProperty("error", out var errorElement) && errorElement.ValueKind == System.Text.Json.JsonValueKind.String)
        {
            error = errorElement.GetString();
        }
        return true;
    }
}
