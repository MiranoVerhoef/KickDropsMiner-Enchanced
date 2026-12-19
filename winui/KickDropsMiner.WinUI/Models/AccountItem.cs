using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace KickDropsMiner_WinUI.Models;

public sealed class AccountItem : INotifyPropertyChanged
{
    private string _name = "";
    private string _kickUsername = "";
    private bool _cookiesValid;
    private string _loginStatus = "unknown";
    private int? _streak;
    private int? _level;
    private double? _levelProgress;
    private string _levelBadge = "";

    public string Id { get; set; } = "";

    /// <summary>"kick" or "twitch". Twitch accounts only show on the Accounts page; the queue is Kick's.</summary>
    public string Platform { get; set; } = "kick";
    public bool IsTwitch => Platform == "twitch";
    public string Login { get; set; } = "";
    private string _twitchState = "";
    private string _twitchDetail = "";

    /// <summary>The Twitch miner: running, starting, sign_in, error or off.</summary>
    public string TwitchState
    {
        get => _twitchState;
        set { if (SetField(ref _twitchState, value)) { Notify(nameof(CookieStatus)); Notify(nameof(SignInAgainVisibility)); } }
    }

    /// <summary>Live channels and the two being watched, shown under the status.</summary>
    public string TwitchDetail
    {
        get => _twitchDetail;
        set { if (SetField(ref _twitchDetail, value)) { Notify(nameof(DetailVisibility)); } }
    }

    public string PlatformText => IsTwitch ? "Twitch" : "Kick";
    public Microsoft.UI.Xaml.Media.Brush PlatformBrush => DropEntry.BrushFor(Platform);
    public Microsoft.UI.Xaml.Visibility KickOnlyVisibility =>
        IsTwitch ? Microsoft.UI.Xaml.Visibility.Collapsed : Microsoft.UI.Xaml.Visibility.Visible;
    public Microsoft.UI.Xaml.Visibility SignInAgainVisibility =>
        IsTwitch && TwitchState == "sign_in" ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;
    public Microsoft.UI.Xaml.Visibility DetailVisibility =>
        TwitchDetail.Length > 0 ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;

    public string Name
    {
        get => _name;
        set => SetField(ref _name, value);
    }

    /// <summary>The Kick user name; Name is the friendly name shown, which can be changed with Rename.</summary>
    public string KickUsername
    {
        get => _kickUsername;
        set
        {
            if (SetField(ref _kickUsername, value))
            {
                Notify(nameof(KickUserText));
            }
        }
    }

    public string KickUserText => IsTwitch ? "@" + Login : string.IsNullOrWhiteSpace(KickUsername) ? "" : "@" + KickUsername;

    public bool CookiesValid
    {
        get => _cookiesValid;
        set
        {
            if (SetField(ref _cookiesValid, value))
            {
                PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(CookieStatus)));
            }
        }
    }

    /// <summary>"ok", "expired" or "unknown": Kick's answer when the backend last checked the login.</summary>
    public string LoginStatus
    {
        get => _loginStatus;
        set
        {
            if (SetField(ref _loginStatus, value))
            {
                PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(CookieStatus)));
            }
        }
    }

    public string CookieStatus => IsTwitch ? TwitchState switch
    {
        "running" => "Earning points",
        "sign_in" => "Sign in again",
        "error" => "Paused, retrying",
        "off" => "Twitch points off",
        _ => "Starting",
    } : LoginStatus switch
    {
        "expired" => "Login expired, sign in again",
        "ok" => "Valid (checked with Kick)",
        _ => CookiesValid ? "Valid" : "Login needed",
    };

    public int? Streak
    {
        get => _streak;
        set { if (SetField(ref _streak, value)) { Notify(nameof(StreakText)); Notify(nameof(HasProfile)); } }
    }

    public int? Level
    {
        get => _level;
        set { if (SetField(ref _level, value)) { Notify(nameof(LevelText)); Notify(nameof(HasProfile)); } }
    }

    public double? LevelProgress
    {
        get => _levelProgress;
        set { if (SetField(ref _levelProgress, value)) { Notify(nameof(LevelPercent)); Notify(nameof(LevelText)); } }
    }

    public string LevelBadge
    {
        get => _levelBadge;
        set => SetField(ref _levelBadge, value);
    }

    public string StreakText => Streak is int days ? $"{days}-day streak" : "";
    public string LevelText => Level is int level
        ? LevelProgress is double progress ? $"Level {level} · {Math.Round(progress * 100)}% to {level + 1}" : $"Level {level}"
        : "";
    public double LevelPercent => (LevelProgress ?? 0) * 100;
    public Microsoft.UI.Xaml.Visibility HasProfile =>
        Streak is not null || Level is not null ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;

    private void Notify(string name) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));

    public event PropertyChangedEventHandler? PropertyChanged;

    public override string ToString() => Name;

    private bool SetField<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return false;
        }

        field = value;
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        return true;
    }
}
