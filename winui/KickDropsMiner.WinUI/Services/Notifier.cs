using Microsoft.Windows.AppNotifications;
using Microsoft.Windows.AppNotifications.Builder;

namespace KickDropsMiner_WinUI.Services;

/// <summary>Windows toast notifications (drop claimed, login needed, updates).</summary>
public static class Notifier
{
    private static bool _registered;

    public static event Action? Activated;

    public static void Register()
    {
        try
        {
            AppNotificationManager.Default.NotificationInvoked += (_, _) => Activated?.Invoke();
            AppNotificationManager.Default.Register();
            _registered = true;
        }
        catch
        {
            _registered = false;
        }
    }

    public static void Unregister()
    {
        if (!_registered)
        {
            return;
        }

        try
        {
            AppNotificationManager.Default.Unregister();
        }
        catch
        {
            // Ignore: the app is exiting.
        }

        _registered = false;
    }

    public static void Show(string title, string message)
    {
        if (!_registered || !AppServices.State.Notifications)
        {
            return;
        }

        try
        {
            var notification = new AppNotificationBuilder()
                .AddText(title)
                .AddText(message)
                .BuildNotification();
            AppNotificationManager.Default.Show(notification);
        }
        catch
        {
            // Notifications are best effort.
        }
    }
}
