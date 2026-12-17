namespace KickDropsMiner_WinUI.Models;

/// <summary>One reward of a drop with several rewards, and how far it is.</summary>
public sealed record RewardLine(string Name, string ProgressText, bool Done)
{
    public double ProgressOpacity => Done ? 1.0 : 0.7;
}
