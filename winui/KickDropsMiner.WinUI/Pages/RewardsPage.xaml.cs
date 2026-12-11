using KickDropsMiner_WinUI.Models;
using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class RewardsPage : Page
{
    public AppState State => AppServices.State;

    public RewardsPage()
    {
        InitializeComponent();
        RewardEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
        DataContext = State;
        Loaded += (_, _) => ApplyTheme();
        ActualThemeChanged += (_, _) => ApplyTheme();
        _ = State.LoadRewardHistoryAsync();
        _ = State.RefreshFromBridgeAsync();
    }

    private void ApplyTheme()
    {
        var dark = ActualTheme == ElementTheme.Dark;
        if (RewardEntry.DarkTheme != dark)
        {
            RewardEntry.DarkTheme = dark;
            DropItem.DarkTheme = dark;
            _ = State.LoadRewardHistoryAsync();  // rebuild rows so the rarity colours follow the theme
        }
    }

    private void Refresh_Click(object sender, RoutedEventArgs e) => _ = State.LoadRewardHistoryAsync();
}
