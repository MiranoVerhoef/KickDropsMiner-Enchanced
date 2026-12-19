using System.Globalization;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace KickDropsMiner_WinUI.Models;

/// <summary>One opened reward case and what it gave.</summary>
public sealed class RewardEntry
{
    private static readonly string[] RarityOrder = ["common", "uncommon", "rare", "epic", "legendary", "mythic"];

    public string Item { get; init; } = "";
    public string Case { get; init; } = "";
    public string Rarity { get; init; } = "";
    public string Type { get; init; } = "";
    public string Image { get; init; } = "";
    public bool Duplicate { get; init; }
    public int WatchMinutes { get; init; }
    public string Account { get; init; } = "";
    public DateTimeOffset ClaimedAt { get; init; }

    /// <summary>Set by the Rewards page from its actual theme.</summary>
    public static bool DarkTheme { get; set; }

    public static int RarityRank(string rarity) => Array.IndexOf(RarityOrder, (rarity ?? "").ToLowerInvariant());

    public string Title => Duplicate
        ? WatchMinutes > 0 ? $"Duplicate · +{WatchMinutes} min watch time" : "Duplicate"
        : string.IsNullOrWhiteSpace(Type) ? ItemName(Item) : $"{ItemName(Item)} {Type}";

    /// <summary>Kick's internal names for some items ("placeholderxp") as people read them ("XP").</summary>
    public static string ItemName(string item)
    {
        var m = System.Text.RegularExpressions.Regex.Match(item ?? "", "^placeholder[ _-]?([a-z0-9]+)$", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        if (!m.Success)
        {
            return item ?? "";
        }
        var name = m.Groups[1].Value;
        return name.Length <= 3 ? name.ToUpperInvariant() : char.ToUpperInvariant(name[0]) + name[1..].ToLowerInvariant();
    }

    public string Subtitle => Case;

    public string RarityText => Duplicate
        ? "Duplicate"
        : string.IsNullOrEmpty(Rarity) ? "Item" : CultureInfo.InvariantCulture.TextInfo.ToTitleCase(Rarity);

    public string TimeText
    {
        get
        {
            // Kick gives some cases a date without a time (00:00:00 UTC): show the day only, not a made-up hour
            if (ClaimedAt.UtcDateTime.TimeOfDay == TimeSpan.Zero)
            {
                return ClaimedAt.UtcDateTime.ToString("ddd d MMM", CultureInfo.CurrentCulture);
            }
            var local = ClaimedAt.ToLocalTime();
            var days = (DateTime.Today - local.Date).Days;
            return days switch
            {
                0 => $"Today {local:HH:mm}",
                1 => $"Yesterday {local:HH:mm}",
                < 7 => local.ToString("ddd HH:mm", CultureInfo.CurrentCulture),
                _ => local.ToString("d MMM HH:mm", CultureInfo.CurrentCulture),
            };
        }
    }

    public ImageSource? ImageSource =>
        Uri.TryCreate(Image, UriKind.Absolute, out var uri) ? new BitmapImage(uri) { DecodePixelHeight = 112 } : null;

    public Visibility ImageVisibility => ImageSource is null ? Visibility.Collapsed : Visibility.Visible;
    public Visibility PlaceholderVisibility => ImageSource is null ? Visibility.Visible : Visibility.Collapsed;
    public string PlaceholderGlyph => Duplicate ? "\uE823" : "\uE7B8";

    // Light / dark colours per rarity.
    private static readonly Dictionary<string, (byte R, byte G, byte B, byte DR, byte DG, byte DB)> Colours = new()
    {
        ["common"] = (0x5F, 0x5E, 0x5A, 0xB4, 0xB2, 0xA9),
        ["uncommon"] = (0x3B, 0x6D, 0x11, 0x97, 0xC4, 0x59),
        ["rare"] = (0x18, 0x5F, 0xA5, 0x85, 0xB7, 0xEB),
        ["epic"] = (0x53, 0x4A, 0xB7, 0xAF, 0xA9, 0xEC),
        ["legendary"] = (0x85, 0x4F, 0x0B, 0xEF, 0x9F, 0x27),
        ["mythic"] = (0xA3, 0x2D, 0x2D, 0xF0, 0x95, 0x95),
    };

    private static readonly Dictionary<string, Brush> BrushCache = [];

    public Brush RarityBrush
    {
        get
        {
            var key = Duplicate || !Colours.ContainsKey(Rarity) ? "common" : Rarity;
            var cacheKey = (DarkTheme ? "d:" : "l:") + key;
            if (!BrushCache.TryGetValue(cacheKey, out var brush))
            {
                var c = Colours[key];
                brush = new SolidColorBrush(DarkTheme
                    ? ColorHelper.FromArgb(255, c.DR, c.DG, c.DB)
                    : ColorHelper.FromArgb(255, c.R, c.G, c.B));
                BrushCache[cacheKey] = brush;
            }
            return brush;
        }
    }
}
