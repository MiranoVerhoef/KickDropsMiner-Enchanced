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
    public bool CanAdd => !IsExpired;
    public string RawJson { get; set; } = "";
}
