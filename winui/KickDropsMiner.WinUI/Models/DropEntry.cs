using System.Globalization;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace KickDropsMiner_WinUI.Models;

/// <summary>One claimed drop on the Rewards page (Drops tab).</summary>
public sealed class DropEntry
{
    public string Reward { get; init; } = "";
    public string Campaign { get; init; } = "";
    public string Game { get; init; } = "";
    public string Account { get; init; } = "";
    public string Platform { get; init; } = "kick";
    public string Image { get; init; } = "";
    public string GameImage { get; init; } = "";
    /// <summary>Null for drops claimed before the history existed.</summary>
    public DateTimeOffset? ClaimedAt { get; init; }
    /// <summary>When the campaign ran; an undated drop was claimed in this window.</summary>
    public DateTimeOffset? CampaignStart { get; init; }
    public DateTimeOffset? CampaignEnd { get; init; }

    /// <summary>The latest it can have been claimed: the campaign's end, or now while it still runs.</summary>
    private DateTimeOffset? ClaimedBy => CampaignEnd is { } end ? (end > DateTimeOffset.Now ? DateTimeOffset.Now : end) : null;

    public string PlatformText => Platform == "twitch" ? "Twitch" : "Kick";

    public string TimeText
    {
        get
        {
            if (ClaimedAt is not { } claimed)
            {
                return ClaimedBy is { } by ? "~" + by.ToLocalTime().ToString("d MMM yyyy", CultureInfo.CurrentCulture) : "Earlier";
            }
            var local = claimed.ToLocalTime();
            var days = (DateTime.Today - local.Date).Days;
            return days switch
            {
                0 => $"Today, {local:HH:mm}",
                1 => $"Yesterday, {local:HH:mm}",
                _ => local.ToString("d MMM, HH:mm", CultureInfo.CurrentCulture),
            };
        }
    }

    public string TimeTooltip
    {
        get
        {
            if (ClaimedAt is { } claimed)
            {
                return claimed.ToLocalTime().ToString("f", CultureInfo.CurrentCulture);
            }
            if (CampaignEnd is { } end)
            {
                var from = CampaignStart is { } start ? start.ToLocalTime().ToString("d MMM", CultureInfo.CurrentCulture) + " to " : "before ";
                return $"Kick doesn't keep the claim date. It was claimed during the campaign, {from}{end.ToLocalTime().ToString("d MMM yyyy", CultureInfo.CurrentCulture)}.";
            }
            return "Claimed before StreamDrop Miner kept this list";
        }
    }

    private static string FullUrl(string url) =>
        string.IsNullOrWhiteSpace(url) ? ""
        : url.StartsWith("http", StringComparison.OrdinalIgnoreCase) ? url
        : "https://ext.cdn.kick.com/" + url.TrimStart('/');

    public ImageSource? ImageSource
    {
        get
        {
            var url = FullUrl(string.IsNullOrWhiteSpace(Image) ? GameImage : Image);
            return Uri.TryCreate(url, UriKind.Absolute, out var uri) ? new BitmapImage(uri) { DecodePixelHeight = 96 } : null;
        }
    }

    public Visibility ImageVisibility => ImageSource is null ? Visibility.Collapsed : Visibility.Visible;
    public Visibility PlaceholderVisibility => ImageSource is null ? Visibility.Visible : Visibility.Collapsed;

    public bool Matches(string platform, string game, string account, string search) =>
        (string.IsNullOrEmpty(platform) || Platform == platform)
        && (string.IsNullOrEmpty(game) || Game == game)
        && (string.IsNullOrEmpty(account) || Account == account)
        && (string.IsNullOrWhiteSpace(search)
            || $"{Reward} {Campaign} {Game} {Account}".Contains(search.Trim(), StringComparison.CurrentCultureIgnoreCase));

    // Kick green / Twitch purple chips, readable in both themes.
    public static bool DarkTheme { get; set; }
    public Brush PlatformBrush => BrushFor(Platform);

    /// <summary>Secondary text that follows the page theme (the app-wide resource is the light one).</summary>
    public static Brush MutedBrush => new SolidColorBrush(DarkTheme
        ? Windows.UI.Color.FromArgb(0xC5, 0xFF, 0xFF, 0xFF) : Windows.UI.Color.FromArgb(0x9E, 0, 0, 0));

    /// <summary>Kick green or Twitch purple, readable on the current theme.</summary>
    public static Brush BrushFor(string platform) => new SolidColorBrush(platform == "twitch"
        ? (DarkTheme ? Windows.UI.Color.FromArgb(255, 0xC9, 0xA6, 0xFF) : Windows.UI.Color.FromArgb(255, 0x6B, 0x3F, 0xB8))
        : (DarkTheme ? Windows.UI.Color.FromArgb(255, 0x53, 0xFC, 0x18) : Windows.UI.Color.FromArgb(255, 0x2E, 0x7D, 0x0A)));
}
