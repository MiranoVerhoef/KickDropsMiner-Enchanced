using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace KickDropsMiner_WinUI.Models;

/// <summary>A Twitch channel on "Now watching": watched for a drop, or "Starting…" while one is found.</summary>
public sealed record TwitchWatchCard
{
    public string Channel { get; init; } = "";
    public string Subtitle { get; init; } = "";
    public int Current { get; init; }
    public int Required { get; init; }
    public bool Starting { get; init; }
    /// <summary>Farmed without being added ("Auto" on Browse drops too).</summary>
    public bool IsAuto { get; init; }
    public string AutoTip { get; init; } = "";
    public Visibility AutoVisibility => IsAuto && !Starting ? Visibility.Visible : Visibility.Collapsed;

    public string Title => Starting ? "Starting…" : Channel;
    public string PillText => Starting ? "Starting" : "LIVE";
    public double Percent => Required > 0 ? Math.Clamp(Current * 100.0 / Required, 0, 100) : 0;
    public string TimeText => Required > 0
        ? $"{DropItem.FormatClock(Current * 60)} of {DropItem.FormatClock(Required * 60)} · {DropItem.FormatClock(Math.Max(0, Required - Current) * 60)} left"
        : "";
    public Visibility BarVisibility => Starting || Required <= 0 ? Visibility.Collapsed : Visibility.Visible;
    public Visibility DotVisibility => Starting ? Visibility.Collapsed : Visibility.Visible;
    public Visibility RingVisibility => Starting ? Visibility.Visible : Visibility.Collapsed;
    public Brush TwitchBrush => DropEntry.BrushFor("twitch");
}

/// <summary>One row of the Twitch queue column on the Main menu: a channel added with Add link,
/// a campaign in priority order, the "more campaigns" note, or a campaign that needs a linked account.</summary>
public sealed record TwitchQueueRow
{
    public string Kind { get; init; } = "campaign";  // manual, campaign, note, link
    public string Id { get; init; } = "";             // campaign id, or the Add link entry's id
    public int Position { get; init; } = -1;          // place in the Twitch order, -1 for none
    public int Count { get; init; }
    public string Title { get; init; } = "";
    public string Subtitle { get; init; } = "";
    public string Meta { get; init; } = "";
    public int Current { get; init; }
    public int Required { get; init; }
    public bool ShowBar { get; init; }
    public string Status { get; init; } = "";
    public string StatusTip { get; init; } = "";
    public bool Active { get; init; }
    public bool CanRemove { get; init; }
    public string LinkUrl { get; init; } = "";
    public string GameImage { get; init; } = "";
    public string Letter { get; init; } = "?";
    public string NoteButton { get; init; } = "";
    /// <summary>Farmed without being added ("Auto" on Browse drops too).</summary>
    public bool IsAuto { get; init; }
    public string AutoTip { get; init; } = "";

    public bool IsNote => Kind == "note";
    public Visibility RowVisibility => IsNote ? Visibility.Collapsed : Visibility.Visible;
    public Visibility NoteVisibility => IsNote ? Visibility.Visible : Visibility.Collapsed;
    public Visibility OrderVisibility => Position >= 0 ? Visibility.Visible : Visibility.Collapsed;
    public string OrderText => (Position + 1).ToString();
    public bool CanUp => Position > 0;
    public bool CanDown => Position >= 0 && Position < Count - 1;
    public double Percent => Required > 0 ? Math.Clamp(Current * 100.0 / Required, 0, 100) : 0;
    public Visibility BarVisibility => ShowBar ? Visibility.Visible : Visibility.Collapsed;
    public Visibility MetaVisibility => Meta.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    public Visibility RemoveVisibility => CanRemove ? Visibility.Visible : Visibility.Collapsed;
    public Visibility LinkVisibility => Kind == "link" && LinkUrl.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    public Visibility StatusVisibility => Kind == "link" && LinkUrl.Length > 0 ? Visibility.Collapsed : Visibility.Visible;
    public Uri? LinkUri => Uri.TryCreate(LinkUrl, UriKind.Absolute, out var uri) ? uri : null;
    public ImageSource? GameImageSource => GameImage.Length > 0 ? new BitmapImage(new Uri(GameImage)) : null;
    public Visibility GameImageVisibility => GameImage.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    public Visibility GameLetterVisibility => GameImage.Length > 0 ? Visibility.Collapsed : Visibility.Visible;
    public Brush TwitchBrush => DropEntry.BrushFor("twitch");
    /// <summary>The green "Watching" pill shows over the grey one (theme brushes come from the XAML).</summary>
    public Visibility ActiveVisibility => Active ? Visibility.Visible : Visibility.Collapsed;
    public Visibility AutoVisibility => IsAuto ? Visibility.Visible : Visibility.Collapsed;
    public double UpOpacity => CanUp ? 1 : 0.3;
    public double DownOpacity => CanDown ? 1 : 0.3;
}

/// <summary>"Now watching" holds Kick drops and Twitch channels side by side.</summary>
public sealed partial class WatchCardSelector : DataTemplateSelector
{
    public DataTemplate? Kick { get; set; }
    public DataTemplate? Twitch { get; set; }

    protected override DataTemplate? SelectTemplateCore(object item) => item is TwitchWatchCard ? Twitch : Kick;
    protected override DataTemplate? SelectTemplateCore(object item, DependencyObject container) => SelectTemplateCore(item);
}
