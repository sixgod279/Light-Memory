using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Reflection;
using System.Windows.Forms;

internal sealed class StartupScreen : UserControl
{
    private readonly Label caption = new Label();
    private readonly StartupProgress progress = new StartupProgress();
    private readonly Bitmap brandImage;
    private readonly Font titleFont = new Font("Segoe UI Semibold", 16, FontStyle.Regular);
    private readonly Font captionFont = new Font("Microsoft YaHei UI", 10);

    internal StartupScreen()
    {
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Dock = DockStyle.Fill;
        BackColor = Color.FromArgb(16, 16, 17);
        AccessibleName = "启动记忆之光";

        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("LightMemory.Brand.png"))
        using (var source = new Bitmap(stream))
            brandImage = new Bitmap(source);

        var center = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 1 };
        center.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        center.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        var stack = new TableLayoutPanel {
            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Anchor = AnchorStyles.None,
            ColumnCount = 1, RowCount = 3, Margin = Padding.Empty
        };
        stack.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var brand = new TableLayoutPanel {
            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Anchor = AnchorStyles.None,
            ColumnCount = 2, RowCount = 1, Margin = new Padding(0, 0, 0, 23)
        };
        brand.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        brand.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        brand.Controls.Add(new PictureBox {
            Image = brandImage, SizeMode = PictureBoxSizeMode.Zoom, Size = new Size(50, 50),
            Anchor = AnchorStyles.None, Margin = new Padding(0, 0, 14, 0), AccessibleName = "记忆之光标志"
        }, 0, 0);
        brand.Controls.Add(new Label {
            Text = "THE LIGHT OF MEMORY", AutoSize = true, Anchor = AnchorStyles.None, Font = titleFont,
            ForeColor = Color.FromArgb(237, 236, 233), Margin = Padding.Empty
        }, 1, 0);
        stack.Controls.Add(brand, 0, 0);
        progress.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        progress.Height = 6;
        progress.Margin = new Padding(0, 0, 0, 12);
        progress.Maximum = 5;
        progress.AccessibleName = "启动进度";
        stack.Controls.Add(progress, 0, 1);
        caption.AutoSize = true;
        caption.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        caption.TextAlign = ContentAlignment.MiddleCenter;
        caption.Font = captionFont;
        caption.MaximumSize = new Size(304, 0);
        caption.Margin = Padding.Empty;
        caption.ForeColor = Color.FromArgb(178, 178, 182);
        stack.Controls.Add(caption, 0, 2);
        center.Controls.Add(stack, 0, 0);
        Controls.Add(center);
        ShowStep(1, "正在准备运行环境…");
    }

    internal void ShowStep(int step, string message)
    {
        progress.Value = step;
        progress.Invalidate();
        caption.Text = message;
    }

    internal void ShowError(string message)
    {
        progress.Visible = false;
        caption.Text = message;
        Visible = true;
        BringToFront();
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (disposing) {
            brandImage.Dispose();
            titleFont.Dispose();
            captionFont.Dispose();
        }
    }

    // Keep native progress values available to accessibility tools while painting the brand colors.
    private sealed class StartupProgress : ProgressBar
    {
        internal StartupProgress()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer |
                     ControlStyles.AllPaintingInWmPaint | ControlStyles.ResizeRedraw, true);
            BackColor = Color.FromArgb(16, 16, 17);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(BackColor);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float thickness = Math.Max(1, ClientSize.Height - 2);
            float left = thickness / 2 + 1, y = ClientSize.Height / 2f;
            float width = ClientSize.Width - 2 * left;
            if (width <= 0) return;
            using (var pen = new Pen(Color.FromArgb(58, 57, 59), thickness)) {
                pen.StartCap = pen.EndCap = LineCap.Round;
                g.DrawLine(pen, left, y, left + width, y);
                pen.Color = Color.FromArgb(237, 194, 126);
                if (Value > 0) g.DrawLine(pen, left, y, left + width * Value / Maximum, y);
            }
        }
    }
}
