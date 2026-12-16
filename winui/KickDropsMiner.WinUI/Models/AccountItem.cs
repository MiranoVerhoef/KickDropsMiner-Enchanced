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

    public string KickUserText => string.IsNullOrWhiteSpace(KickUsername) ? "" : "@" + KickUsername;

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

    public string CookieStatus => LoginStatus switch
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
