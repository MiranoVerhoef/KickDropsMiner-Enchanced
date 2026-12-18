using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Services;

public static class DialogTheme
{
    /// <summary>Shows a dialog in the app's own Light/Dark choice: a dialog takes Windows' theme otherwise.</summary>
    public static Windows.Foundation.IAsyncOperation<ContentDialogResult> ShowThemedAsync(this ContentDialog dialog)
    {
        if (dialog.XamlRoot?.Content is FrameworkElement page)
        {
            dialog.RequestedTheme = page.ActualTheme;
        }
        return dialog.ShowAsync();
    }
}
