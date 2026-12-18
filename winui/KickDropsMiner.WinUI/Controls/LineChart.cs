using System.Globalization;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Shapes;
using Windows.Foundation;
using Windows.UI;

namespace KickDropsMiner_WinUI.Controls;

/// <summary>One point on the chart: a time (Unix ms) and a value.</summary>
public sealed class ChartPoint(long x, double y)
{
    public long X { get; } = x;
    public double Y { get; } = y;
}

/// <summary>A marker on the chart: a streak, a prediction, a raid.</summary>
public sealed class ChartMarker(long x, Color color, string text)
{
    public long X { get; } = x;
    public Color Color { get; } = color;
    public string Text { get; } = text;
}

/// <summary>Points over time as a filled line, with coloured markers. Drawn again on every resize.</summary>
public sealed class LineChart : Grid
{
    private readonly Canvas _canvas = new();
    private List<ChartPoint> _points = [];
    private List<ChartMarker> _markers = [];

    public LineChart()
    {
        Children.Add(_canvas);
        SizeChanged += (_, _) => Draw();
        ActualThemeChanged += (_, _) => Draw();
        MinHeight = 120;
    }

    internal void SetData(List<ChartPoint> points, List<ChartMarker>? markers = null)
    {
        _points = points;
        _markers = markers ?? [];
        Draw();
    }

    private Color LineColor => ActualTheme == ElementTheme.Light ? Color.FromArgb(255, 0x77, 0x2C, 0xE8) : Color.FromArgb(255, 0xC9, 0xA6, 0xFF);

    /// <summary>Short labels with enough digits that the grid lines never read the same.</summary>
    private static string Short(double value, double step)
    {
        var culture = CultureInfo.CurrentCulture;
        if (value >= 1_000_000 && step >= 1_000)
        {
            var digits = step >= 100_000 ? 1 : step >= 10_000 ? 2 : 3;
            return (value / 1_000_000).ToString("F" + digits, culture) + "M";
        }
        if (value >= 10_000 && value < 1_000_000 && step >= 100)
        {
            return (value / 1_000).ToString(step >= 1_000 ? "F0" : "F1", culture) + "k";
        }
        return value.ToString("N0", culture);
    }

    private void Draw()
    {
        _canvas.Children.Clear();
        double width = ActualWidth, height = ActualHeight;
        if (width < 40 || height < 40)
        {
            return;
        }
        var label = new SolidColorBrush(ActualTheme == ElementTheme.Light ? Color.FromArgb(0x9E, 0, 0, 0) : Color.FromArgb(0xC5, 0xFF, 0xFF, 0xFF));
        if (_points.Count == 0)
        {
            var empty = new TextBlock { Text = "No points yet", Foreground = label };
            Canvas.SetLeft(empty, width / 2 - 40);
            Canvas.SetTop(empty, height / 2 - 10);
            _canvas.Children.Add(empty);
            return;
        }
        const double left = 64, bottom = 22, top = 8, right = 8;
        double plotW = width - left - right, plotH = height - top - bottom;
        long minX = _points[0].X, maxX = _points[^1].X;
        double minY = _points.Min(p => p.Y), maxY = _points.Max(p => p.Y);
        if (maxX == minX) { maxX = minX + 1; }
        if (Math.Abs(maxY - minY) < 1) { maxY += 1; minY = Math.Max(0, minY - 1); }
        double pad = (maxY - minY) * 0.08;
        minY = Math.Max(0, minY - pad);
        maxY += pad;
        double X(long x) => left + (x - minX) / (double)(maxX - minX) * plotW;
        double Y(double y) => top + plotH - (y - minY) / (maxY - minY) * plotH;

        // grid lines and labels
        var gridBrush = (Brush)Application.Current.Resources["CardStrokeColorDefaultBrush"];
        for (var i = 0; i <= 3; i++)
        {
            var value = minY + (maxY - minY) * i / 3;
            var y = Y(value);
            _canvas.Children.Add(new Line { X1 = left, X2 = width - right, Y1 = y, Y2 = y, Stroke = gridBrush, StrokeThickness = 1 });
            var text = new TextBlock { Text = Short(value, (maxY - minY) / 3), FontSize = 11, Foreground = label };
            Canvas.SetLeft(text, 0);
            Canvas.SetTop(text, y - 8);
            _canvas.Children.Add(text);
        }
        foreach (var (x, align) in new[] { (minX, 0.0), (maxX, 1.0) })
        {
            var day = DateTimeOffset.FromUnixTimeMilliseconds(x).ToLocalTime().ToString("d MMM", CultureInfo.CurrentCulture);
            var text = new TextBlock { Text = day, FontSize = 11, Foreground = label };
            text.Measure(new Size(200, 40));
            Canvas.SetLeft(text, X(x) - text.DesiredSize.Width * align);
            Canvas.SetTop(text, height - bottom + 4);
            _canvas.Children.Add(text);
        }

        var color = LineColor;
        var line = new Polyline { Stroke = new SolidColorBrush(color), StrokeThickness = 2, StrokeLineJoin = PenLineJoin.Round };
        var fill = new Polygon { Fill = new SolidColorBrush(Color.FromArgb(40, color.R, color.G, color.B)) };
        fill.Points.Add(new Point(X(_points[0].X), top + plotH));
        foreach (var p in _points)
        {
            var point = new Point(X(p.X), Y(p.Y));
            line.Points.Add(point);
            fill.Points.Add(point);
        }
        fill.Points.Add(new Point(X(_points[^1].X), top + plotH));
        _canvas.Children.Add(fill);
        _canvas.Children.Add(line);

        foreach (var marker in _markers)
        {
            if (marker.X < minX || marker.X > maxX)
            {
                continue;
            }
            var value = _points.LastOrDefault(p => p.X <= marker.X, _points[0]).Y;
            var dot = new Ellipse
            {
                Width = 9,
                Height = 9,
                Fill = new SolidColorBrush(marker.Color),
                Stroke = new SolidColorBrush(Colors.Black) { Opacity = 0.35 },
                StrokeThickness = 1,
            };
            ToolTipService.SetToolTip(dot, DateTimeOffset.FromUnixTimeMilliseconds(marker.X).ToLocalTime()
                .ToString("d MMM HH:mm", CultureInfo.CurrentCulture) + "  " + marker.Text);
            Canvas.SetLeft(dot, X(marker.X) - 4.5);
            Canvas.SetTop(dot, Y(value) - 4.5);
            _canvas.Children.Add(dot);
        }
    }
}
