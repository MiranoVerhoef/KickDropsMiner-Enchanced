using System.Diagnostics;
using System.Net.Http.Headers;
using System.Reflection;
using System.Text.Json;

namespace KickDropsMiner_WinUI.Services;

public sealed record UpdateInfo(Version Version, string Tag, string PageUrl, string? SetupUrl);

/// <summary>Checks GitHub releases for a newer installer and runs it on request.</summary>
public static class UpdateService
{
    private const string LatestReleaseUrl = "https://api.github.com/repos/MiranoVerhoef/KickDropsMiner-Enchanced/releases/latest";
    private static readonly HttpClient Http = CreateClient();

    public static Version CurrentVersion { get; } = Normalize(Assembly.GetExecutingAssembly().GetName().Version ?? new Version(0, 0, 0));

    public static async Task<UpdateInfo?> CheckAsync()
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, LatestReleaseUrl);
            request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/vnd.github+json"));
            using var response = await Http.SendAsync(request).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                return null;
            }

            await using var stream = await response.Content.ReadAsStreamAsync().ConfigureAwait(false);
            using var document = await JsonDocument.ParseAsync(stream).ConfigureAwait(false);
            var root = document.RootElement;
            var tag = root.TryGetProperty("tag_name", out var tagElement) ? tagElement.GetString() ?? "" : "";
            if (!Version.TryParse(tag.TrimStart('v', 'V'), out var version))
            {
                return null;
            }

            version = Normalize(version);
            if (version <= CurrentVersion)
            {
                return null;
            }

            string? setupUrl = null;
            if (root.TryGetProperty("assets", out var assets) && assets.ValueKind == JsonValueKind.Array)
            {
                foreach (var asset in assets.EnumerateArray())
                {
                    var name = asset.TryGetProperty("name", out var nameElement) ? nameElement.GetString() ?? "" : "";
                    if (name.EndsWith("_Setup.exe", StringComparison.OrdinalIgnoreCase)
                        && asset.TryGetProperty("browser_download_url", out var url))
                    {
                        setupUrl = url.GetString();
                        break;
                    }
                }
            }

            var page = root.TryGetProperty("html_url", out var pageElement) ? pageElement.GetString() ?? "" : "";
            return new UpdateInfo(version, tag, page, setupUrl);
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Downloads the installer to %TEMP% and starts it. Returns false on failure.</summary>
    public static async Task<bool> DownloadAndRunAsync(UpdateInfo update)
    {
        if (string.IsNullOrWhiteSpace(update.SetupUrl))
        {
            OpenPage(update.PageUrl);
            return false;
        }

        try
        {
            var target = Path.Combine(Path.GetTempPath(), $"KickDropsMiner_{update.Tag}_Setup.exe");
            using (var response = await Http.GetAsync(update.SetupUrl, HttpCompletionOption.ResponseHeadersRead).ConfigureAwait(false))
            {
                response.EnsureSuccessStatusCode();
                await using var file = File.Create(target);
                await response.Content.CopyToAsync(file).ConfigureAwait(false);
            }

            Process.Start(new ProcessStartInfo(target) { UseShellExecute = true });
            return true;
        }
        catch
        {
            OpenPage(update.PageUrl);
            return false;
        }
    }

    public static void OpenPage(string url)
    {
        if (string.IsNullOrWhiteSpace(url))
        {
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch
        {
            // No browser available.
        }
    }

    private static Version Normalize(Version version) => new(version.Major, Math.Max(0, version.Minor), Math.Max(0, version.Build));

    private static HttpClient CreateClient()
    {
        var client = new HttpClient { Timeout = TimeSpan.FromMinutes(5) };
        client.DefaultRequestHeaders.UserAgent.Add(new ProductInfoHeaderValue("KickDropsMiner", "updater"));
        return client;
    }
}
