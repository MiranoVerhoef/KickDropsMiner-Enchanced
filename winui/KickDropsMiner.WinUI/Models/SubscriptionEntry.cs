using System.Globalization;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Windows.UI;

namespace KickDropsMiner_WinUI.Models;

/// <summary>A subscription on the Subscriptions page: a gift sub you received, or your own.</summary>
public sealed class SubscriptionEntry
{
    public string Channel { get; init; } = "";
    public string Account { get; init; } = "";
    public string Platform { get; init; } = "twitch";
    public string Kind { get; init; } = "gift";
    public string Tier { get; init; } = "";
    public string Gifter { get; init; } = "";
    public DateTimeOffset? ReceivedAt { get; init; }
    public DateTimeOffset? EndsAt { get; init; }
    public bool Renews { get; init; }  // your own sub that renews by itself

    public bool Active => EndsAt is { } end && end > DateTimeOffset.Now;
    public string GifterText => Kind switch
    {
        "gift" => Gifter.Length > 0 ? Gifter : "Anonymous",
        "prime" => "Prime",
        _ => "You",
    };
    public string TierText => Tier.Length > 0 ? Tier : "Sub";
    public string ReceivedText => ReceivedAt is { } at ? at.ToLocalTime().ToString("d MMM", CultureInfo.CurrentCulture) : "";
    public string ReceivedTooltip => ReceivedAt is { } at ? at.ToLocalTime().ToString("f", CultureInfo.CurrentCulture) : "Unknown";

    public double DaysLeft => EndsAt is { } end ? Math.Max(0, (end - DateTimeOffset.Now).TotalDays) : 0;

    public string LeftText
    {
        get
        {
            if (EndsAt is not { } end)
            {
                return "";
            }
            if (!Active)
            {
                return "Ended " + end.ToLocalTime().ToString("d MMM yyyy", CultureInfo.CurrentCulture);
            }
            var days = (int)Math.Floor(DaysLeft);
            if (days <= 0)
            {
                return Renews ? "Renews today" : "Ends today";
            }
            return $"{(Renews ? "renews " : "")}in {days} day{(days == 1 ? "" : "s")}";
        }
    }

    public string EndsTooltip => EndsAt is { } end ? "Ends " + end.ToLocalTime().ToString("f", CultureInfo.CurrentCulture) : "";

    /// <summary>How much of the month is left, for the bar (a gift sub runs about 30 days).</summary>
    public double LeftFraction => Active ? Math.Clamp(DaysLeft / 30.0, 0.03, 1) : 0;
    public bool EndingSoon => Active && DaysLeft < 7;
    public Visibility BarVisibility => Active ? Visibility.Visible : Visibility.Collapsed;

    public Brush LeftBrush => EndingSoon
        ? new SolidColorBrush(DropEntry.DarkTheme ? Color.FromArgb(255, 0xFF, 0xB8, 0x6B) : Color.FromArgb(255, 0xB4, 0x5A, 0x00))
        : DropEntry.MutedBrush;

    public Brush BarBrush => DropEntry.BrushFor(Platform);
    public string Initial => Channel.Length > 0 ? Channel[..1].ToUpperInvariant() : "?";
    public string PlatformText => Platform == "kick" ? "Kick" : "Twitch";
    public Brush PlatformBrush => DropEntry.BrushFor(Platform);
    public Brush AvatarBrush => new PointsChannel { Channel = Channel }.AvatarBrush;

    public bool Matches(string platform, string account, string search) =>
        (platform.Length == 0 || Platform == platform)
        && (account.Length == 0 || Account.Equals(account, StringComparison.OrdinalIgnoreCase))
        && (search.Length == 0 || Channel.Contains(search, StringComparison.OrdinalIgnoreCase)
            || Gifter.Contains(search, StringComparison.OrdinalIgnoreCase));
}
