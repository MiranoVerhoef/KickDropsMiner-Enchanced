using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace KickDropsMiner_WinUI.Models;

/// <summary>A Twitch drop being farmed, as a row on the Main menu.</summary>
public sealed class TwitchDropRow
{
    public string Title { get; init; } = "";
    public string Subtitle { get; init; } = "";
    public string Creator { get; init; } = "";
    public int Current { get; init; }
    public int Required { get; init; }
    public string Account { get; init; } = "";
    public string Status { get; init; } = "";
    public string StatusTip { get; init; } = "";
    public string GameImage { get; init; } = "";
    public string Game { get; init; } = "";

    public string ProgressText => $"{Current} / {Required} min";
    public double Percent => Required > 0 ? Math.Clamp(Current * 100.0 / Required, 0, 100) : 0;
    public string GameLetter => Game.Length > 0 ? Game[..1].ToUpperInvariant() : "?";
    public ImageSource? GameImageSource => GameImage.Length > 0 ? new BitmapImage(new Uri(GameImage)) : null;
    public Visibility GameImageVisibility => GameImage.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    public Visibility GameLetterVisibility => GameImage.Length > 0 ? Visibility.Collapsed : Visibility.Visible;
    public Brush TwitchBrush => DropEntry.BrushFor("twitch");
}

/// <summary>A channel earning Twitch points right now, for the Main menu strip.</summary>
public sealed record EarningCard
{
    public string Name { get; init; } = "";
    public string Subtitle { get; init; } = "";
    public bool IsChannel { get; init; } = true;
    public Visibility ChipVisibility => IsChannel ? Visibility.Visible : Visibility.Collapsed;
    public Brush TwitchBrush => DropEntry.BrushFor("twitch");
}

/// <summary>Twitch's box art addresses carry {width}x{height} placeholders.</summary>
public static class TwitchImages
{
    public static string BoxArt(string url) => (url ?? "").Replace("{width}", "144").Replace("{height}", "192");
}
