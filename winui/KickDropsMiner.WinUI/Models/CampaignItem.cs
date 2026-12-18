namespace KickDropsMiner_WinUI.Models;

public sealed class CampaignItem
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string Game { get; set; } = "";
    public string Creator { get; set; } = "";
    public string Drop { get; set; } = "";
    public string Time { get; set; } = "";
    public string Status { get; set; } = "";
    public string Rewards { get; set; } = "";
    public string Channels { get; set; } = "";
    public string GameImage { get; set; } = "";
    public string RewardImage { get; set; } = "";
    public string EndsAt { get; set; } = "";
    public bool IsExpired { get; set; }
    public bool IsUpcoming { get; set; }
    public string StartsText { get; set; } = "";
    public string StartsAtSort { get; set; } = "";
    public IReadOnlyList<string> RewardList { get; set; } = [];
    /// <summary>One row per reward, for the Upcoming section.</summary>
    public IReadOnlyList<UpcomingReward> RewardRows { get; set; } = [];
    public bool IsClaimed => Status == "claimed";
    /// <summary>A claimed drop can't be watched again: no Add (as on the Docker page).</summary>
    public bool CanAdd => !IsExpired && !IsClaimed;
    public Microsoft.UI.Xaml.Visibility AddVisibility => IsClaimed ? Microsoft.UI.Xaml.Visibility.Collapsed : Microsoft.UI.Xaml.Visibility.Visible;
    public string StatusLabel => Status switch
    {
        "claimed" => "Claimed",
        "in_progress" or "in progress" => "In progress",
        "expired" => "Ended",
        "upcoming" => "Upcoming",
        _ => "Active",
    };
    public string RawJson { get; set; } = "";
}

/// <summary>All upcoming rewards of one game, with one button to add them all.</summary>
public sealed class UpcomingGroup
{
    public string Game { get; init; } = "";
    public string GameImage { get; init; } = "";
    public string Summary { get; init; } = "";
    public string AddText { get; init; } = "";
    public IReadOnlyList<UpcomingReward> Rows { get; init; } = [];
    public IReadOnlyList<CampaignItem> Campaigns { get; init; } = [];
}

/// <summary>A single reward of an upcoming campaign, shown as its own row.</summary>
public sealed class UpcomingReward
{
    public string Game { get; init; } = "";
    public string GameImage { get; init; } = "";
    /// <summary>The reward's own picture, or the game's when Kick has none.</summary>
    public string Image { get; init; } = "";
    public string Creator { get; init; } = "";
    public string Name { get; init; } = "";
    public string Time { get; init; } = "";
    public string StartsText { get; init; } = "";
    public CampaignItem Campaign { get; init; } = null!;
}
