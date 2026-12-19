using System.Globalization;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Windows.UI;

namespace KickDropsMiner_WinUI.Models;

/// <summary>One channel on the Points page: its balance and today's gain.</summary>
public sealed class PointsChannel
{
    public string Channel { get; init; } = "";
    public string Account { get; init; } = "";
    public string Platform { get; init; } = "twitch";
    public long Points { get; init; }
    public long Today { get; init; }
    public bool Streak { get; init; }
    public DateTimeOffset? LastSeen { get; init; }

    public static string Short(long value) => value switch
    {
        >= 1_000_000 => (value / 1_000_000d).ToString("0.##", CultureInfo.CurrentCulture) + "M",
        >= 10_000 => (value / 1_000d).ToString("0.#", CultureInfo.CurrentCulture) + "k",
        _ => value.ToString("N0", CultureInfo.CurrentCulture),
    };

    public string PointsText => Short(Points);
    public string PointsTooltip => Points.ToString("N0", CultureInfo.CurrentCulture) + " points";
    public string GainText => (Today >= 0 ? "+" : "") + Today.ToString("N0", CultureInfo.CurrentCulture);
    public string StreakText => Streak ? "Streak kept today" : "";
    public string LastSeenText => LastSeen is not { } seen ? "" : "Last change " + seen.ToLocalTime().ToString("d MMM yyyy, HH:mm", CultureInfo.CurrentCulture);
    public string Initial => Channel.Length > 0 ? Channel[..1].ToUpperInvariant() : "?";
    public string PlatformText => Platform == "kick" ? "Kick" : "Twitch";
    public Brush PlatformBrush => DropEntry.BrushFor(Platform);

    /// <summary>A steady colour per channel for its round avatar.</summary>
    public Brush AvatarBrush
    {
        get
        {
            Color[] colors =
            [
                Color.FromArgb(255, 0x7C, 0x3A, 0xED), Color.FromArgb(255, 0xBE, 0x18, 0x5D), Color.FromArgb(255, 0x0E, 0x74, 0x90),
                Color.FromArgb(255, 0xA1, 0x62, 0x07), Color.FromArgb(255, 0x4D, 0x7C, 0x0F), Color.FromArgb(255, 0xC2, 0x41, 0x0C),
                Color.FromArgb(255, 0x25, 0x63, 0xEB), Color.FromArgb(255, 0x0F, 0x76, 0x6E),
            ];
            var hash = Channel.Aggregate(17, (h, c) => unchecked(h * 31 + c));
            return new SolidColorBrush(colors[(hash & 0x7fffffff) % colors.Length]);
        }
    }

    public Brush GainBrush => Today switch
    {
        > 0 => new SolidColorBrush(DropEntry.DarkTheme ? Color.FromArgb(255, 0x7D, 0xDC, 0x6F) : Color.FromArgb(255, 0x1A, 0x7F, 0x37)),
        < 0 => new SolidColorBrush(DropEntry.DarkTheme ? Color.FromArgb(255, 0xFF, 0x7B, 0x7B) : Color.FromArgb(255, 0xC4, 0x2B, 0x1C)),
        _ => DropEntry.MutedBrush,
    };

    public bool Matches(string account, string search) =>
        (account.Length == 0 || Account.Equals(account, StringComparison.OrdinalIgnoreCase))
        && (search.Length == 0 || Channel.Contains(search, StringComparison.OrdinalIgnoreCase));
}
