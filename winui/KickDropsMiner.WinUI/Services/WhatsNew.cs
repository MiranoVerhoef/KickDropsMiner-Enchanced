using System.Text.RegularExpressions;
using Microsoft.UI.Text;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Services;

/// <summary>"What's new" after an update: the release notes shipped with the app, the newest open, older ones folded.</summary>
public static class WhatsNew
{
    private static string SeenFile => Path.Combine(AppPaths.DataDir, "whats_new_seen.txt");

    public static string CurrentVersion =>
        System.Reflection.Assembly.GetExecutingAssembly().GetName().Version?.ToString(3) ?? "";

    private static string? NotesDir()
    {
        foreach (var dir in new[]
                 {
                     Path.Combine(AppContext.BaseDirectory, "release-notes"),
                     Path.Combine(AppPaths.CodeRoot, "docs", "release-notes"),
                 })
        {
            if (Directory.Exists(dir))
            {
                return dir;
            }
        }
        return null;
    }

    public static IReadOnlyList<(string Version, string Text)> Notes(int limit = 8)
    {
        var dir = NotesDir();
        if (dir is null)
        {
            return Array.Empty<(string, string)>();
        }
        var notes = new List<(Version Key, string Version, string Text)>();
        foreach (var file in Directory.EnumerateFiles(dir, "v*.md"))
        {
            var version = Path.GetFileNameWithoutExtension(file)[1..];
            if (Version.TryParse(version, out var key))
            {
                notes.Add((key, version, File.ReadAllText(file)));
            }
        }
        return notes.OrderByDescending(n => n.Key).Take(limit).Select(n => (n.Version, n.Text)).ToList();
    }

    /// <summary>Shows the dialog once per version (or always with force).</summary>
    public static async Task ShowAsync(XamlRoot root, bool force = false)
    {
        var current = CurrentVersion;
        string seen;
        try
        {
            seen = File.Exists(SeenFile) ? File.ReadAllText(SeenFile).Trim() : "";
        }
        catch (IOException)
        {
            seen = "";
        }
        if (!force && seen == current)
        {
            return;
        }
        var notes = Notes();
        if (notes.Count == 0)
        {
            return;
        }
        try
        {
            Directory.CreateDirectory(AppPaths.DataDir);
            File.WriteAllText(SeenFile, current);
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }

        var list = new StackPanel { Spacing = 6 };
        for (var i = 0; i < notes.Count; i++)
        {
            var (version, text) = notes[i];
            list.Children.Add(new Expander
            {
                Header = version == current ? $"Version {version} (this version)" : $"Version {version}",
                IsExpanded = i == 0,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Left,
                Content = Render(text),
            });
        }
        var dialog = new ContentDialog
        {
            Title = "What's new",
            Content = new ScrollViewer { Content = list, MaxHeight = 520, Padding = new Thickness(0, 0, 12, 0) },
            CloseButtonText = "Got it",
            DefaultButton = ContentDialogButton.Close,
            XamlRoot = root,
        };
        dialog.Resources["ContentDialogMaxWidth"] = 760.0;
        await dialog.ShowAsync();
    }

    private static string Plain(string line) => Regex.Replace(line, @"\*\*(.+?)\*\*|`(.+?)`", m => m.Groups[1].Success ? m.Groups[1].Value : m.Groups[2].Value);

    private static UIElement Render(string markdown)
    {
        var panel = new StackPanel { Spacing = 4 };
        foreach (var raw in markdown.Split('\n'))
        {
            var line = raw.TrimEnd('\r', ' ');
            if (line.Length == 0)
            {
                continue;
            }
            if (line.StartsWith('#'))
            {
                panel.Children.Add(new TextBlock
                {
                    Text = Plain(line.TrimStart('#', ' ')),
                    FontWeight = FontWeights.SemiBold,
                    Margin = new Thickness(0, 8, 0, 0),
                    TextWrapping = TextWrapping.WrapWholeWords,
                });
            }
            else if (line.TrimStart().StartsWith("- "))
            {
                var grid = new Grid { ColumnSpacing = 8 };
                grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                grid.Children.Add(new TextBlock { Text = "\u2022" });
                var body = new TextBlock { Text = Plain(line.TrimStart()[2..]), TextWrapping = TextWrapping.WrapWholeWords };
                Grid.SetColumn(body, 1);
                grid.Children.Add(body);
                panel.Children.Add(grid);
            }
            else
            {
                panel.Children.Add(new TextBlock { Text = Plain(line), TextWrapping = TextWrapping.WrapWholeWords });
            }
        }
        return panel;
    }
}
