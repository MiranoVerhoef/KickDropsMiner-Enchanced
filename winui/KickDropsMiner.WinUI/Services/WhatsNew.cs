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
        var notes = new List<(Version Key, bool Beta, string Version, string Text)>();
        foreach (var file in Directory.EnumerateFiles(dir, "v*.md"))
        {
            var version = Path.GetFileNameWithoutExtension(file)[1..];
            // v3.0.0-beta.md holds the test builds of 3.0.0, newest on top; the real 3.0.0 notes replace it
            var beta = version.EndsWith("-beta", StringComparison.OrdinalIgnoreCase);
            if (Version.TryParse(beta ? version[..^5] : version, out var key))
            {
                notes.Add((key, beta, beta ? $"{key} test builds" : version, File.ReadAllText(file)));
            }
        }
        // test builds first (opened): the release removes the beta file, so the final version shows its own notes
        return notes.OrderByDescending(n => n.Key).ThenByDescending(n => n.Beta).Take(limit).Select(n => (n.Version, n.Text)).ToList();
    }

    /// <summary>What was seen: the version, plus the newest test build ("## 3.0.0-beta.11") so each one shows once.</summary>
    private static string SeenKey(IReadOnlyList<(string Version, string Text)> notes)
    {
        var current = CurrentVersion;
        var top = notes.FirstOrDefault(n => n.Version.StartsWith(current, StringComparison.Ordinal) && n.Version.EndsWith("test builds", StringComparison.Ordinal));
        var heading = top.Text is null ? null : Regex.Match(top.Text, @"^##\s+(\S+)", RegexOptions.Multiline);
        return heading is { Success: true } ? $"{current} {heading.Groups[1].Value}" : current;
    }

    /// <summary>Shows the dialog once per version (or always with force).</summary>
    public static async Task ShowAsync(XamlRoot root, bool force = false)
    {
        var current = CurrentVersion;
        var notes = Notes();
        var key = SeenKey(notes);
        string seen;
        try
        {
            seen = File.Exists(SeenFile) ? File.ReadAllText(SeenFile).Trim() : "";
        }
        catch (IOException)
        {
            seen = "";
        }
        if (!force && seen == key)
        {
            return;
        }
        if (notes.Count == 0)
        {
            return;
        }
        try
        {
            Directory.CreateDirectory(AppPaths.DataDir);
            File.WriteAllText(SeenFile, key);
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
                Header = version == current || version == $"{current} test builds" ? $"Version {version} (this version)" : $"Version {version}",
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

        // Shown by itself after an update: closes after 20 seconds unless you start reading (as on the Docker page)
        DispatcherTimer? timer = null;
        if (!force)
        {
            var left = 20;
            dialog.CloseButtonText = $"Got it ({left})";
            timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            timer.Tick += (_, _) =>
            {
                left--;
                if (left <= 0)
                {
                    timer.Stop();
                    dialog.Hide();
                    return;
                }
                dialog.CloseButtonText = $"Got it ({left})";
            };
            void Stop()
            {
                if (timer.IsEnabled)
                {
                    timer.Stop();
                    dialog.CloseButtonText = "Got it";
                }
            }
            dialog.PointerPressed += (_, _) => Stop();
            dialog.PointerWheelChanged += (_, _) => Stop();
            dialog.KeyDown += (_, _) => Stop();
            dialog.AddHandler(UIElement.PointerPressedEvent, new Microsoft.UI.Xaml.Input.PointerEventHandler((_, _) => Stop()), true);
            dialog.AddHandler(UIElement.PointerWheelChangedEvent, new Microsoft.UI.Xaml.Input.PointerEventHandler((_, _) => Stop()), true);
            timer.Start();
        }
        await dialog.ShowThemedAsync();
        timer?.Stop();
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
