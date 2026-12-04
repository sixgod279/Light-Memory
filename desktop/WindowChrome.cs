using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

// Keep Windows sizing, snapping and taskbar behaviour while using the client area for the title bar.
internal class AppWindow : Form
{
    private const int WmNcCalcSize = 0x83, WmNcHitTest = 0x84, WmGetMinMaxInfo = 0x24;
    [StructLayout(LayoutKind.Sequential)]
    private struct MinMaxInfo { public Point reserved, maxSize, maxPosition, minTrack, maxTrack; }
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr window);
    protected float WindowScale()
    {
        if (!IsHandleCreated) return 1;
        try { return Math.Max(1, GetDpiForWindow(Handle) / 96f); }
        catch (EntryPointNotFoundException) { using (var g = CreateGraphics()) return g.DpiX / 96f; }
    }

    protected AppWindow()
    {
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        FormBorderStyle = FormBorderStyle.None;
    }

    protected override CreateParams CreateParams
    {
        get {
            var args = base.CreateParams;
            args.Style |= 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000; // thick frame, minimize, maximize, system menu
            return args;
        }
    }

    internal void ToggleMaximize()
    {
        WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WmNcCalcSize) { m.Result = IntPtr.Zero; return; }
        base.WndProc(ref m);
        if (m.Msg == WmGetMinMaxInfo) {
            var monitor = Screen.FromHandle(m.HWnd);
            var work = monitor.WorkingArea;
            var limits = (MinMaxInfo)Marshal.PtrToStructure(m.LParam, typeof(MinMaxInfo));
            limits.maxPosition = new Point(work.Left - monitor.Bounds.Left, work.Top - monitor.Bounds.Top);
            limits.maxSize = new Point(work.Width, work.Height);
            Marshal.StructureToPtr(limits, m.LParam, false);
        } else if (m.Msg == WmNcHitTest && m.Result.ToInt32() == 1 && WindowState == FormWindowState.Normal) {
            int coordinates = unchecked((int)m.LParam.ToInt64());
            var p = PointToClient(new Point((short)coordinates, (short)(coordinates >> 16)));
            int edge = Padding.Left;
            bool left=p.X<edge, right=p.X>=ClientSize.Width-edge, top=p.Y<edge, bottom=p.Y>=ClientSize.Height-edge;
            if (top) m.Result = (IntPtr)(left ? 13 : right ? 14 : 12);
            else if (bottom) m.Result = (IntPtr)(left ? 16 : right ? 17 : 15);
            else if (left || right) m.Result = (IntPtr)(left ? 10 : 11);
        }
    }
}

internal sealed class WindowControls : FlowLayoutPanel
{
    private readonly ToolTip hints = new ToolTip();
    private readonly CaptionButton maximize;

    internal WindowControls(AppWindow window)
    {
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        WrapContents = false;
        BackColor = Color.FromArgb(16, 16, 17);
        AccessibleName = "窗口控制";
        AddButton("最小化", () => window.WindowState = FormWindowState.Minimized);
        maximize = AddButton(window.WindowState == FormWindowState.Maximized ? "还原" : "最大化", window.ToggleMaximize);
        AddButton("关闭", window.Close);
        window.SizeChanged += delegate {
            if (window.WindowState != FormWindowState.Minimized)
                SetLabel(maximize, window.WindowState == FormWindowState.Maximized ? "还原" : "最大化");
        };
    }

    private CaptionButton AddButton(string label, Action action)
    {
        var button = new CaptionButton { Size = new Size(46, 50), Margin = Padding.Empty, FlatStyle = FlatStyle.Flat };
        button.AccessibleRole = AccessibleRole.PushButton;
        button.FlatAppearance.BorderSize = 0;
        button.FlatAppearance.MouseOverBackColor = label == "关闭" ? Color.FromArgb(186, 47, 56) : Color.FromArgb(48, 48, 51);
        button.FlatAppearance.MouseDownBackColor = label == "关闭" ? Color.FromArgb(153, 41, 50) : Color.FromArgb(62, 62, 66);
        button.Click += delegate { action(); };
        SetLabel(button, label);
        Controls.Add(button);
        return button;
    }

    private void SetLabel(CaptionButton button, string label)
    {
        button.AccessibleName = label;
        button.Text = label;
        hints.SetToolTip(button, label);
        button.Invalidate();
    }

    internal void FitScale(float scale)
    {
        var size = new Size((int)Math.Round(46 * scale), (int)Math.Round(55 * scale));
        if (maximize.Size == size) return;
        SuspendLayout();
        foreach (Control button in Controls) button.Size = size;
        ResumeLayout(true);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) hints.Dispose();
        base.Dispose(disposing);
    }

    private sealed class CaptionButton : Button
    {
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            bool hover = ClientRectangle.Contains(PointToClient(MousePosition));
            g.Clear(hover ? (Capture && MouseButtons == MouseButtons.Left ? FlatAppearance.MouseDownBackColor :
                FlatAppearance.MouseOverBackColor) : BackColor);
            if (Focused && ShowFocusCues)
                ControlPaint.DrawFocusRectangle(g, Rectangle.Inflate(ClientRectangle,-3,-3));
            float scale = ClientSize.Width / 46f, side = 10 * scale;
            float x = (float)Math.Floor((ClientSize.Width-side)/2), y = (float)Math.Floor((ClientSize.Height-side)/2);
            using (var pen = new Pen(Color.FromArgb(230,230,233), Math.Max(1, scale))) {
                switch (AccessibleName) {
                    case "最小化": g.DrawLine(pen,x,y+side/2,x+side,y+side/2); break;
                    case "最大化": g.DrawRectangle(pen,x,y,side,side); break;
                    case "还原":
                        g.DrawLines(pen,new[]{new PointF(x+2*scale,y+2*scale),new PointF(x+2*scale,y),new PointF(x+side,y),new PointF(x+side,y+side-2*scale),new PointF(x+side-2*scale,y+side-2*scale)});
                        g.DrawRectangle(pen,x,y+2*scale,side-2*scale,side-2*scale); break;
                    case "关闭":
                        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                        g.DrawLine(pen,x,y,x+side,y+side); g.DrawLine(pen,x+side,y,x,y+side); break;
                }
            }
        }
    }
}
