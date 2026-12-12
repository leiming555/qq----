using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

public static class QQWindowCapture
{
    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    struct Point { public int X, Y; }

    [StructLayout(LayoutKind.Sequential)]
    struct LastInput { public uint Size, Time; }

    [StructLayout(LayoutKind.Sequential)]
    struct MouseInput { public int X, Y; public uint Data, Flags, Time; public UIntPtr Extra; }

    [StructLayout(LayoutKind.Sequential)]
    struct KeyInput { public ushort Key, Scan; public uint Flags, Time; public UIntPtr Extra; }

    [StructLayout(LayoutKind.Explicit)]
    struct InputData
    {
        [FieldOffset(0)] public MouseInput Mouse;
        [FieldOffset(0)] public KeyInput Key;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Input { public uint Type; public InputData Data; }

    [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr window, IntPtr dc, uint flags);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out Rect rectangle);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW")]
    static extern IntPtr SendMessageTimeout(IntPtr window, uint message, UIntPtr wParam,
        IntPtr lParam, uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window, uint kind);
    [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] static extern uint SendInput(uint count, Input[] inputs, int size);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LastInput last);
    [DllImport("user32.dll")] public static extern uint GetClipboardSequenceNumber();

    public static bool IsForeground(IntPtr window)
    {
        return window == GetForegroundWindow() && !IsIconic(window);
    }

    public static long InputStamp()
    {
        var last = new LastInput { Size = (uint)Marshal.SizeOf(typeof(LastInput)) };
        return GetLastInputInfo(ref last) ? (long)last.Time : -1;
    }

    public static long IdleMilliseconds()
    {
        long stamp = InputStamp();
        return stamp < 0 ? -1 : (long)unchecked((uint)Environment.TickCount - (uint)stamp);
    }

    public static bool ActivateIfIdle(IntPtr window)
    {
        if (IsIconic(window) || IdleMilliseconds() < 8000 || !PointerAvailable()) return false;
        if (SetForegroundWindow(window) && IsForeground(window)) return true;
        // Activate an exposed, non-interactive title bar using an ordinary desktop click.
        IntPtr dpi = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            Rect rect;
            if (!GetWindowRect(window, out rect)) return false;
            var point = new Point { X = (rect.Left + rect.Right) / 2, Y = rect.Top + 20 };
            var coords = new IntPtr(unchecked((point.Y << 16) | (point.X & 0xffff)));
            UIntPtr hit;
            // WM_NCHITTEST must return HTCAPTION. Never click a covered window or a client control.
            if (GetAncestor(WindowFromPoint(point), 2) != window ||
                SendMessageTimeout(window, 0x84, UIntPtr.Zero, coords, 2, 150, out hit) == IntPtr.Zero ||
                hit.ToUInt64() != 2 || IdleMilliseconds() < 8000 || !PointerAvailable() ||
                !SetCursorPos(point.X, point.Y) || GetAncestor(WindowFromPoint(point), 2) != window ||
                !PointerAvailable() || !LeftClick()) return false;
            return IsForeground(window);
        } finally {
            if (dpi != IntPtr.Zero) SetThreadDpiAwarenessContext(dpi);
        }
    }

    public static Bitmap Capture(IntPtr window)
    {
        if (IsIconic(window)) return null;
        Rect rect;
        IntPtr dpi = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            if (!GetWindowRect(window, out rect)) return null;
            int width = rect.Right - rect.Left, height = rect.Bottom - rect.Top;
            if (width < 500 || height < 500 || width > 5000 || height > 4000) return null;
            var image = new Bitmap(width, height, PixelFormat.Format24bppRgb);
            bool copied;
            using (var graphics = Graphics.FromImage(image)) {
                IntPtr dc = graphics.GetHdc();
                try { copied = PrintWindow(window, dc, 2); }
                finally { graphics.ReleaseHdc(dc); }
            }
            if (copied) return image;
            image.Dispose();
            return null;
        } finally {
            if (dpi != IntPtr.Zero) SetThreadDpiAwarenessContext(dpi);
        }
    }

    public static int HistoryBottom(Bitmap image)
    {
        // The thin divider separates chat history from the toolbar and composer.
        int center = image.Width / 2;
        for (int y = image.Height * 45 / 100; y < image.Height * 85 / 100; y++) {
            var line = image.GetPixel(center, y);
            if (Math.Abs(line.R - image.GetPixel(center, y - 2).R) < 8 ||
                Math.Abs(line.R - image.GetPixel(center, y + 2).R) < 8) continue;
            int matching = 0;
            for (int sample = 1; sample < 20; sample++) {
                if (image.GetPixel(image.Width * sample / 20, y) == line) matching++;
            }
            if (matching >= 17) return y;
        }
        return 0;
    }

    public static Rectangle[] IncomingBubbles(Bitmap image, int top, int bottom)
    {
        int left = Math.Min(104, image.Width * 78 / 1000);
        int backgroundX = left / 8;
        int maximumX = image.Width * 3 / 4;
        var bubbles = new List<Rectangle>();
        if (left >= maximumX) return bubbles.ToArray();

        // The left inset of received bubbles is solid even when their text is short.
        int start = -1;
        for (int y = top; y <= bottom; y++) {
            var color = image.GetPixel(left, y);
            var background = image.GetPixel(backgroundX, y);
            int difference = Math.Abs(color.R - background.R);
            bool fill = y < bottom && difference >= 8 && difference <= 65 &&
                Math.Abs(color.R - color.G) <= 2 && Math.Abs(color.R - color.B) <= 2;
            if (fill) {
                if (start < 0) start = y;
                continue;
            }
            if (start < 0) continue;
            int first = start;
            start = -1;
            if (first == top || y - first < 24) continue;

            int right = left;
            for (int sample = 1; sample <= 3; sample++) {
                int row = first + (y - first) * sample / 4;
                var ink = image.GetPixel(left, row);
                for (int x = maximumX - 1; x > right; x--) {
                    if (image.GetPixel(x, row) == ink) { right = x; break; }
                }
            }
            if (right - left < 16) continue;
            bubbles.Add(Rectangle.FromLTRB(left - 3, Math.Max(top, first - 3),
                Math.Min(maximumX, right + 3), Math.Min(bottom, y + 3)));
        }
        return bubbles.ToArray();
    }

    public static Rectangle Composer(Bitmap image, int divider)
    {
        int height = image.Height - divider;
        return Rectangle.FromLTRB(
            image.Width / 65, divider + height * 19 / 100,
            image.Width * 98 / 100, divider + height * 73 / 100
        );
    }

    public static bool ComposerEmpty(Bitmap image, Rectangle area)
    {
        var background = image.GetPixel(area.Right - 4, area.Bottom - 4);
        int changedColumns = 0;
        for (int x = area.Left; x < area.Right; x++) {
            for (int y = area.Top; y < area.Bottom; y += 2) {
                var pixel = image.GetPixel(x, y);
                if (Math.Abs(pixel.R - background.R) < 12 &&
                    Math.Abs(pixel.G - background.G) < 12 &&
                    Math.Abs(pixel.B - background.B) < 12) continue;
                // A thin blinking insertion caret can occupy a few columns.
                if (++changedColumns >= 4) return false;
                break;
            }
        }
        return true;
    }

    public static System.Drawing.Point SendButton(Bitmap image, int divider)
    {
        int composerHeight = image.Height - divider;
        int y = image.Height - composerHeight * 15 / 100;
        int sampleY = y - composerHeight / 25;
        int left = -1, right = -1;
        for (int x = image.Width * 84 / 100; x < image.Width * 99 / 100; x++) {
            var pixel = image.GetPixel(x, sampleY);
            if (pixel.B < 140 || pixel.B - pixel.G < 28 || pixel.G - pixel.R < 26) continue;
            if (left < 0) left = x;
            right = x;
        }
        if (left < image.Width * 84 / 100 || right - left < image.Width / 18 ||
            right - left > image.Width / 6 || right < image.Width * 93 / 100)
            return System.Drawing.Point.Empty;
        // The left part submits the text. The right segment opens a menu.
        return new System.Drawing.Point(left + (right - left) / 3, y);
    }

    static bool PointerAvailable()
    {
        return (GetAsyncKeyState(0x01) & 0x8000) == 0 && (GetAsyncKeyState(0x02) & 0x8000) == 0 &&
            (GetAsyncKeyState(0x10) & 0x8000) == 0 && (GetAsyncKeyState(0x11) & 0x8000) == 0 &&
            (GetAsyncKeyState(0x12) & 0x8000) == 0;
    }

    static bool InputAvailable(IntPtr window)
    {
        return IsForeground(window) && PointerAvailable();
    }

    static bool LeftClick()
    {
        var down = new Input { Data = new InputData { Mouse = new MouseInput { Flags = 0x02 } } };
        var up = new Input { Data = new InputData { Mouse = new MouseInput { Flags = 0x04 } } };
        return SendInput(2, new[] { down, up }, Marshal.SizeOf(typeof(Input))) == 2;
    }

    public static bool Click(IntPtr window, int width, int height, int x, int y)
    {
        if (!InputAvailable(window)) return false;
        IntPtr dpi = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            Rect rect;
            if (!GetWindowRect(window, out rect) || rect.Right - rect.Left != width ||
                rect.Bottom - rect.Top != height) return false;
            var point = new Point { X = rect.Left + x, Y = rect.Top + y };
            if (GetAncestor(WindowFromPoint(point), 2) != window || !SetCursorPos(point.X, point.Y) ||
                !InputAvailable(window)) return false;
            return LeftClick();
        } finally {
            if (dpi != IntPtr.Zero) SetThreadDpiAwarenessContext(dpi);
        }
    }

    public static bool ControlKey(IntPtr window, ushort key)
    {
        if (!InputAvailable(window)) return false;
        var inputs = new[] { Key(0x11, false), Key(key, false), Key(key, true), Key(0x11, true) };
        return SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(Input))) == inputs.Length;
    }

    static Input Key(ushort key, bool release)
    {
        return new Input {
            Type = 1, Data = new InputData { Key = new KeyInput { Key = key, Flags = release ? 2U : 0U } }
        };
    }
}
