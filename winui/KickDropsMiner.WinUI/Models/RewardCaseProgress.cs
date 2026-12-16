using System.ComponentModel;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Collections.ObjectModel;
using System.Text.Json;

namespace KickDropsMiner_WinUI.Models;

/// <summary>An open reward case and how far it is filled.</summary>
public sealed class RewardCaseProgress : INotifyPropertyChanged
{
    private int _watchedSeconds;
    private int _targetSeconds;
    private string _endsAt = "";

    public string Key { get; init; } = "";
    public string AccountId { get; init; } = "";
    public string Account { get; init; } = "";
    public string Name { get; init; } = "";

    public int WatchedSeconds { get => _watchedSeconds; set { if (Set(ref _watchedSeconds, value)) Changed(); } }
    public int TargetSeconds { get => _targetSeconds; set { if (Set(ref _targetSeconds, value)) Changed(); } }
    public string EndsAt { get => _endsAt; set { if (Set(ref _endsAt, value)) OnPropertyChanged(nameof(Detail)); } }

    public Microsoft.UI.Xaml.Media.Brush Accent => DropItem.CaseBrush;

    public double ProgressPercent => TargetSeconds > 0 ? Math.Clamp(WatchedSeconds * 100.0 / TargetSeconds, 0, 100) : 0;

    public string MinutesText
    {
        get
        {
            var watched = WatchedSeconds / 60;
            var target = TargetSeconds / 60;
            var left = Math.Max(0, TargetSeconds - WatchedSeconds);
            return left > 0
                ? $"{watched} / {target} min · {DropItem.FormatClock(left)} left"
                : $"{watched} / {target} min · ready to claim";
        }
    }

    /// <summary>Account, plus the last day for event cases such as Christmas.</summary>
    public string Detail => DateTimeOffset.TryParse(EndsAt, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var ends)
        ? $"{Account} · event until {ends.ToLocalTime().AddSeconds(-1):d MMM}"
        : Account;

    /// <summary>Update a list in place from the backend's reward_cases / cases array.</summary>
    public static void Sync(ObservableCollection<RewardCaseProgress> target, JsonElement array)
    {
        var incoming = new List<RewardCaseProgress>();
        if (array.ValueKind == JsonValueKind.Array)
        {
            foreach (var row in array.EnumerateArray())
            {
                string Str(string name) => row.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";
                int Int(string name) => row.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt32(out var i) ? i : 0;
                incoming.Add(new RewardCaseProgress
                {
                    Key = Str("account_id") + "|" + Str("name"),
                    AccountId = Str("account_id"),
                    Account = Str("account"),
                    Name = Str("name"),
                    WatchedSeconds = Int("watched_seconds"),
                    TargetSeconds = Int("target_seconds"),
                    EndsAt = Str("ends_at"),
                });
            }
        }

        if (!incoming.Select(c => c.Key).SequenceEqual(target.Select(c => c.Key)))
        {
            target.Clear();
            foreach (var item in incoming)
            {
                target.Add(item);
            }
            return;
        }

        for (var i = 0; i < incoming.Count; i++)
        {
            target[i].WatchedSeconds = incoming[i].WatchedSeconds;
            target[i].TargetSeconds = incoming[i].TargetSeconds;
            target[i].EndsAt = incoming[i].EndsAt;
        }
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    private void Changed()
    {
        OnPropertyChanged(nameof(ProgressPercent));
        OnPropertyChanged(nameof(MinutesText));
    }

    private void OnPropertyChanged([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));

    private bool Set<T>(ref T field, T value, [CallerMemberName] string? name = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return false;
        }
        field = value;
        OnPropertyChanged(name);
        return true;
    }
}
