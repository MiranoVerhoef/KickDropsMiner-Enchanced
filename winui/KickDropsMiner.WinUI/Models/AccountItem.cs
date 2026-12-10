using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace KickDropsMiner_WinUI.Models;

public sealed class AccountItem : INotifyPropertyChanged
{
    private string _name = "";
    private bool _cookiesValid;

    public string Id { get; set; } = "";

    public string Name
    {
        get => _name;
        set => SetField(ref _name, value);
    }

    public bool CookiesValid
    {
        get => _cookiesValid;
        set
        {
            if (SetField(ref _cookiesValid, value))
            {
                PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(CookieStatus)));
            }
        }
    }

    public string CookieStatus => CookiesValid ? "Valid" : "Login needed";

    public event PropertyChangedEventHandler? PropertyChanged;

    public override string ToString() => Name;

    private bool SetField<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return false;
        }

        field = value;
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        return true;
    }
}
