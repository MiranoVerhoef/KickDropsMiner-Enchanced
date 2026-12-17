using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace KickDropsMiner_WinUI.Models;

/// <summary>One reward of a drop with several rewards, and how far it is: a tile in the queue row.</summary>
public sealed record RewardLine(string Name, string ProgressText, bool Done, string Image = "", double Percent = 0)
{
    public double ProgressOpacity => Done ? 1.0 : 0.7;

    public ImageSource? ImageSource => KickImage.Source(Image, 68);
    public Visibility ImageVisibility => ImageSource is null ? Visibility.Collapsed : Visibility.Visible;
}

/// <summary>Kick gives most pictures as a path on its image server.</summary>
public static class KickImage
{
    public static string Url(string url) =>
        string.IsNullOrWhiteSpace(url) || url.StartsWith("http", StringComparison.OrdinalIgnoreCase)
            ? url ?? ""
            : "https://ext.cdn.kick.com/" + url.TrimStart('/');

    public static ImageSource? Source(string url, int decodeHeight) =>
        Uri.TryCreate(Url(url), UriKind.Absolute, out var uri) ? new BitmapImage(uri) { DecodePixelHeight = decodeHeight } : null;
}
