namespace KickDropsMiner_WinUI.Services;

/// <summary>
/// Where the app keeps user data and where it finds the Python backend.
/// User data lives in %LOCALAPPDATA%\KickDropsMiner so it survives reinstalls;
/// older versions kept it in the install folder's utils\ directory.
/// </summary>
public static class AppPaths
{
    public static string DataDir { get; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "KickDropsMiner");

    /// <summary>Folder holding the Python sources (dev checkout) or the app itself (installed).</summary>
    public static string CodeRoot { get; } = FindCodeRoot() ?? AppContext.BaseDirectory;

    public static string LegacyDataDir => Path.Combine(CodeRoot, "utils");

    /// <summary>Bundled backend built with PyInstaller, present in installed builds.</summary>
    public static string BundledBackend => Path.Combine(AppContext.BaseDirectory, "backend", "kdm-backend.exe");

    public static string? ExistingConfigFile()
    {
        foreach (var dir in new[] { DataDir, LegacyDataDir })
        {
            var path = Path.Combine(dir, "config.json");
            if (File.Exists(path))
            {
                return path;
            }
        }

        return null;
    }

    private static string? FindCodeRoot()
    {
        var directory = AppContext.BaseDirectory;
        for (var i = 0; i < 10 && directory is not null; i++)
        {
            if (File.Exists(Path.Combine(directory, "winui_bridge.py")) && Directory.Exists(Path.Combine(directory, "core")))
            {
                return directory;
            }

            directory = Directory.GetParent(directory)?.FullName;
        }

        return null;
    }
}
