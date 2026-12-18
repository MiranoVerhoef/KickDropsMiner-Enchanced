using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Runtime.CompilerServices;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;

namespace KickDropsMiner_WinUI.Models;

public sealed class DropItem : INotifyPropertyChanged
{
    public string Id { get; set; } = "";

    private int _index;
    private int _order;
    private string _drop = "";
    private string _creator = "";
    private string _account = "";
    private int _targetSeconds;
    private int _watchedSeconds;
    private string _status = "Queued";
    private bool _isManualLink;
    private bool _isLive;
    private bool _isRewardCase;

    // Card colours per theme: green for drops, purple for reward cases.
    // Created on first use, which is on the UI thread (brushes are thread-bound).
    private static Brush? _dropLight, _dropDark, _caseLight, _caseDark;

    private static Brush Solid(byte r, byte g, byte b) => new SolidColorBrush(ColorHelper.FromArgb(255, r, g, b));

    /// <summary>Set by the main page from its actual theme.</summary>
    public static bool DarkTheme { get; set; }

    public int Index
    {
        get => _index;
        set => SetField(ref _index, value);
    }

    /// <summary>Place in the queue order (1 = watched first); 0 for reward-case rows, which are not ordered.</summary>
    public int Order
    {
        get => _order;
        set
        {
            if (SetField(ref _order, value))
            {
                OnPropertyChanged(nameof(OrderText));
                OnPropertyChanged(nameof(OrderVisibility));
            }
        }
    }

    public string OrderText => Order > 0 ? Order.ToString() : "";
    public Microsoft.UI.Xaml.Visibility OrderVisibility =>
        Order > 0 ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;

    public string Drop
    {
        get => _drop;
        set { if (SetField(ref _drop, value)) { OnPropertyChanged(nameof(CardSubtitle)); OnPropertyChanged(nameof(DisplayTitle)); } }
    }

    public string Creator
    {
        get => _creator;
        set { if (SetField(ref _creator, value)) OnPropertyChanged(nameof(QueueMeta)); }
    }

    public string Account
    {
        get => _account;
        set { if (SetField(ref _account, value)) OnPropertyChanged(nameof(QueueMeta)); }
    }

    public int TargetSeconds
    {
        get => _targetSeconds;
        set
        {
            if (SetField(ref _targetSeconds, value))
            {
                OnPropertyChanged(nameof(Progress));
                OnCardChanged();
            }
        }
    }

    public int WatchedSeconds
    {
        get => _watchedSeconds;
        set
        {
            if (SetField(ref _watchedSeconds, value))
            {
                OnPropertyChanged(nameof(Progress));
                OnCardChanged();
            }
        }
    }

    public string Status
    {
        get => _status;
        set { if (SetField(ref _status, value)) { OnPropertyChanged(nameof(WatchingVisibility)); OnPropertyChanged(nameof(StatusLabel)); } }
    }

    /// <summary>The queue row's last line, as on the Docker page: creator · 123h 11m / 250h · account.</summary>
    public string QueueMeta => string.Join(" · ", new[]
    {
        Creator,
        TargetSeconds > 0 ? $"{FormatClock(WatchedSeconds)} / {FormatClock(TargetSeconds)}" : $"watched {FormatClock(WatchedSeconds)}",
        Account,
    }.Where(x => !string.IsNullOrEmpty(x)));
    public Visibility QueueBarVisibility => TargetSeconds > 0 && RewardLines.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
    public Visibility EditVisibility => IsManualLink ? Visibility.Visible : Visibility.Collapsed;
    public string StatusLabel => WontFinish ? $"{Status} · late" : Status;
    public Visibility WatchingVisibility => Status == "Watching" ? Visibility.Visible : Visibility.Collapsed;

    public string Url { get; set; } = "";

    private string _title = "";
    private string _subtitle = "";

    /// <summary>Campaign name, set for a drop with several rewards; the row then lists each reward.</summary>
    public string Title
    {
        get => _title;
        set { if (SetField(ref _title, value)) OnPropertyChanged(nameof(DisplayTitle)); }
    }

    public string Subtitle
    {
        get => _subtitle;
        set { if (SetField(ref _subtitle, value)) OnPropertyChanged(nameof(DisplaySubtitle)); }
    }

    public string DisplayTitle => string.IsNullOrWhiteSpace(Title) ? Drop : Title;
    public string DisplaySubtitle => string.IsNullOrWhiteSpace(Title) ? Url : Subtitle;

    /// <summary>One line per reward with its own progress (empty for a drop with one reward).</summary>
    public System.Collections.ObjectModel.ObservableCollection<RewardLine> RewardLines { get; } = new();

    public Microsoft.UI.Xaml.Visibility RewardLinesVisibility =>
        RewardLines.Count > 0 ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;

    public void SetRewardLines(IReadOnlyList<RewardLine> lines)
    {
        if (lines.SequenceEqual(RewardLines))
        {
            return;
        }
        RewardLines.Clear();
        foreach (var line in lines)
        {
            RewardLines.Add(line);
        }
        OnPropertyChanged(nameof(RewardLinesVisibility));
        OnPropertyChanged(nameof(QueueBarVisibility));
    }

    public string AccountId { get; set; } = "";

    private string _game = "";
    private string _gameImage = "";
    private string _finishNote = "";
    private bool _wontFinish;
    private int? _kickCountedMinutes;

    public string Game { get => _game; set { if (SetField(ref _game, value)) OnPropertyChanged(nameof(GameLetter)); } }

    /// <summary>The game's picture in front of the row; a letter when Kick has none.</summary>
    public string GameImage
    {
        get => _gameImage;
        set
        {
            if (SetField(ref _gameImage, value))
            {
                OnPropertyChanged(nameof(GameImageSource));
                OnPropertyChanged(nameof(GameImageVisibility));
                OnPropertyChanged(nameof(GameLetterVisibility));
            }
        }
    }

    public Microsoft.UI.Xaml.Media.ImageSource? GameImageSource => KickImage.Source(GameImage, 80);
    public Visibility GameImageVisibility => string.IsNullOrWhiteSpace(GameImage) ? Visibility.Collapsed : Visibility.Visible;
    public Visibility GameLetterVisibility => string.IsNullOrWhiteSpace(GameImage) ? Visibility.Visible : Visibility.Collapsed;
    public string GameLetter
    {
        get
        {
            var name = string.IsNullOrWhiteSpace(Game) ? DisplayTitle : Game;
            return string.IsNullOrWhiteSpace(name) ? "?" : name.Trim()[..1].ToUpperInvariant();
        }
    }

    /// <summary>Set when the drop can't finish before its campaign ends.</summary>
    public bool WontFinish
    {
        get => _wontFinish;
        set { if (SetField(ref _wontFinish, value)) { OnPropertyChanged(nameof(WarningVisibility)); OnPropertyChanged(nameof(NotesVisibility)); OnPropertyChanged(nameof(StatusLabel)); } }
    }

    public string FinishNote { get => _finishNote; set => SetField(ref _finishNote, value); }

    private string _startsNote = "";

    /// <summary>"Starts Sat 20 Dec 18:00 (in 3d 4h)" for a drop that has not started yet.</summary>
    public string StartsNote
    {
        get => _startsNote;
        set
        {
            if (SetField(ref _startsNote, value))
            {
                OnPropertyChanged(nameof(StartsVisibility));
                OnPropertyChanged(nameof(NotesVisibility));
            }
        }
    }

    public Visibility StartsVisibility => string.IsNullOrEmpty(StartsNote) ? Visibility.Collapsed : Visibility.Visible;
    public Visibility WarningVisibility => WontFinish ? Visibility.Visible : Visibility.Collapsed;

    /// <summary>Minutes Kick added to this drop in the last hour (proof watching counts); null when not measured yet.</summary>
    public int? KickCountedMinutes
    {
        get => _kickCountedMinutes;
        set
        {
            if (SetField(ref _kickCountedMinutes, value))
            {
                OnPropertyChanged(nameof(KickCountedText));
                OnPropertyChanged(nameof(KickCountedVisibility));
                OnPropertyChanged(nameof(NotesVisibility));
            }
        }
    }

    public string KickCountedText => KickCountedMinutes is { } minutes ? $"Kick counted {minutes}m in the last hour" : "";
    public Visibility KickCountedVisibility => KickCountedMinutes is null ? Visibility.Collapsed : Visibility.Visible;
    public Visibility NotesVisibility =>
        WontFinish || KickCountedMinutes is not null || !string.IsNullOrEmpty(StartsNote) ? Visibility.Visible : Visibility.Collapsed;

    public bool IsManualLink
    {
        get => _isManualLink;
        set { if (SetField(ref _isManualLink, value)) OnPropertyChanged(nameof(EditVisibility)); }
    }

    /// <summary>The watcher reports the stream as live (only while Status is Watching).</summary>
    public bool IsLive
    {
        get => _isLive;
        set
        {
            if (SetField(ref _isLive, value))
            {
                OnPropertyChanged(nameof(PillText));
            }
        }
    }

    /// <summary>A stream watched to fill Kick's reward cases rather than a drop.</summary>
    public bool IsRewardCase
    {
        get => _isRewardCase;
        set
        {
            if (SetField(ref _isRewardCase, value))
            {
                OnPropertyChanged(nameof(PillText));
                OnPropertyChanged(nameof(AccentBrush));
            }
        }
    }

    // --- "Now watching" card ---

    public bool HasTarget => TargetSeconds > 0;

    /// <summary>Every open reward case for this stream's account (reward case rows only).</summary>
    public ObservableCollection<RewardCaseProgress> Cases { get; } = [];

    public bool ShowCases => IsRewardCase && Cases.Count > 0;
    public Visibility CasesVisibility => ShowCases ? Visibility.Visible : Visibility.Collapsed;
    public Visibility SingleVisibility => ShowCases ? Visibility.Collapsed : Visibility.Visible;

    public string CardSubtitle => ShowCases
        ? $"{Cases.Count} open reward case{(Cases.Count == 1 ? "" : "s")} · {Account}"
        : Drop;

    /// <summary>Purple used for reward cases, in the current theme.</summary>
    public static Brush CaseBrush => DarkTheme ? _caseDark ??= Solid(0xAF, 0xA9, 0xEC) : _caseLight ??= Solid(0x53, 0x4A, 0xB7);

    public void CasesChanged()
    {
        OnPropertyChanged(nameof(CardSubtitle));
        OnPropertyChanged(nameof(ShowCases));
        OnPropertyChanged(nameof(CasesVisibility));
        OnPropertyChanged(nameof(SingleVisibility));
        OnPropertyChanged(nameof(TargetVisibility));
    }

    public Visibility TargetVisibility => HasTarget && !ShowCases ? Visibility.Visible : Visibility.Collapsed;

    public double ProgressPercent => HasTarget ? Math.Clamp(WatchedSeconds * 100.0 / TargetSeconds, 0, 100) : 0;

    public string TimeText
    {
        get
        {
            if (!HasTarget)
            {
                return $"Watching for {FormatClock(WatchedSeconds)}";
            }

            var remaining = Math.Max(0, TargetSeconds - WatchedSeconds);
            return $"{FormatClock(WatchedSeconds)} of {FormatClock(TargetSeconds)} · {FormatClock(remaining)} left";
        }
    }

    public string PillText => IsRewardCase ? "Reward case" : IsLive ? "LIVE" : "Starting";

    public Brush AccentBrush => IsRewardCase
        ? CaseBrush
        : DarkTheme ? _dropDark ??= Solid(0x6C, 0xCB, 0x5F) : _dropLight ??= Solid(0x0F, 0x7B, 0x0F);

    public void RefreshTheme() => OnPropertyChanged(nameof(AccentBrush));

    public static string FormatClock(int seconds)
    {
        seconds = Math.Max(0, seconds);
        var hours = seconds / 3600;
        var minutes = seconds % 3600 / 60;
        if (hours > 0)
        {
            return minutes > 0 ? $"{hours}h {minutes}m" : $"{hours}h";
        }

        return minutes > 0 ? $"{minutes}m" : seconds == 0 ? "0m" : $"{seconds}s";
    }

    private void OnCardChanged()
    {
        OnPropertyChanged(nameof(HasTarget));
        OnPropertyChanged(nameof(TargetVisibility));
        OnPropertyChanged(nameof(ProgressPercent));
        OnPropertyChanged(nameof(TimeText));
        OnPropertyChanged(nameof(QueueMeta));
        OnPropertyChanged(nameof(QueueBarVisibility));
    }

    public string Progress
    {
        get
        {
            if (TargetSeconds <= 0)
            {
                return $"Manual | {FormatDuration(WatchedSeconds)}";
            }

            var remaining = Math.Max(0, TargetSeconds - WatchedSeconds);
            return $"{FormatDuration(WatchedSeconds)} / {FormatDuration(TargetSeconds)} | {FormatDuration(remaining)} left";
        }
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    public static string FormatDuration(int seconds)
    {
        seconds = Math.Max(0, seconds);
        var minutes = seconds / 60;
        var secs = seconds % 60;
        return minutes > 0 ? $"{minutes}m {secs}s" : $"{secs}s";
    }

    private bool SetField<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return false;
        }

        field = value;
        OnPropertyChanged(propertyName);
        return true;
    }

    private void OnPropertyChanged([CallerMemberName] string? propertyName = null)
    {
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
    }
}
