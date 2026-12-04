using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Entry
{
    internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    internal static readonly string Runtime = Path.Combine(Root, "desktop", "runtime");

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern bool SetDllDirectory(string path);

    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs args)
        {
            string name = new AssemblyName(args.Name).Name;
            if (name != "Microsoft.Web.WebView2.Core" && name != "Microsoft.Web.WebView2.WinForms") return null;
            return Assembly.LoadFrom(Path.Combine(Runtime, name + ".dll"));
        };
        SetDllDirectory(Runtime);
        try { Run(); }
        catch (Exception)
        {
            MessageBox.Show("桌面组件加载失败。请将程序与项目里的 desktop 文件夹放在一起，再重新打开。",
                            "记忆之光", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void Run() { Application.Run(new MemoryWindow()); }
}

internal sealed class MemoryWindow : AppWindow
{
    private readonly WebView2 view = new WebView2();
    private readonly StartupScreen startup = new StartupScreen();
    private readonly WindowControls windowControls;
    private Uri origin;

    internal MemoryWindow()
    {
        Text = "记忆之光 · The Light of Memory";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1280, 850);
        MinimumSize = new Size(640, 480);
        WindowState = FormWindowState.Maximized;
        BackColor = startup.BackColor;
        windowControls = new WindowControls(this);
        view.DefaultBackgroundColor = BackColor;
        view.Dock = DockStyle.Fill;
        Controls.Add(view);
        Controls.Add(startup);
        startup.BringToFront();
        Controls.Add(windowControls);
        windowControls.BringToFront();
        AdjustChrome();
        SizeChanged += delegate { AdjustChrome(); };
        windowControls.SizeChanged += delegate { AdjustChrome(); };
        Shown += async delegate { await OpenAsync(); };
    }

    private void AdjustChrome()
    {
        if (windowControls == null || WindowState == FormWindowState.Minimized) return;
        windowControls.FitScale(WindowScale());
        var edge = WindowState == FormWindowState.Maximized ? 0 : Math.Max(4, SystemInformation.FrameBorderSize.Width);
        Padding = new Padding(edge);
        windowControls.Location = new Point(ClientSize.Width - edge - windowControls.Width, edge);
    }

    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (m.Msg == 0x02E0) AdjustChrome(); // WM_DPICHANGED
    }

    private void ShowStartupError(string message)
    {
        startup.ShowError(message);
        windowControls.BringToFront();
    }

    private static Uri ReadSession()
    {
        string python = Path.Combine(Entry.Runtime, "python", "python.exe");
        string script = Path.Combine(Entry.Root, "desktop", "session.py");
        if (!File.Exists(python) || !File.Exists(script))
            throw new InvalidOperationException("缺少桌面运行文件。请将程序放回完整项目目录。");
        var start = new ProcessStartInfo(python, "-B -X utf8 \"" + script + "\"") {
            UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Entry.Root,
            RedirectStandardOutput = true, RedirectStandardError = true, StandardErrorEncoding = Encoding.UTF8
        };
        using (var process = Process.Start(start))
        {
            var output = process.StandardOutput.ReadToEndAsync();
            var errors = process.StandardError.ReadToEndAsync();
            if (!process.WaitForExit(35000)) {
                process.Kill();
                throw new InvalidOperationException("连接本地记忆库超时，请重新打开程序。");
            }
            string detail = errors.Result.Trim();
            if (process.ExitCode != 0)
                throw new InvalidOperationException(detail.Length > 0 && detail.Length < 180 ? detail : "无法打开本地记忆库。请检查项目目录是否可写。");
            Uri uri;
            if (!Uri.TryCreate(output.Result.Trim(), UriKind.Absolute, out uri) || uri.Scheme != "http" ||
                uri.Host != "127.0.0.1" || uri.UserInfo != "" || !uri.AbsolutePath.StartsWith("/open/", StringComparison.Ordinal))
                throw new InvalidOperationException("本地记忆库返回了无效的入口。");
            return uri;
        }
    }

    private bool IsLocal(Uri uri)
    {
        return origin != null && uri.Scheme == origin.Scheme && uri.Host == origin.Host &&
               uri.Port == origin.Port && uri.UserInfo.Length == 0;
    }

    private static void OpenExternal(Uri uri, bool clicked)
    {
        if (!clicked || !(uri.Scheme == "https" || (uri.Scheme == "obsidian" && uri.Host == "open"))) return;
        try { Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) {
            MessageBox.Show("系统找不到可以打开此链接的应用。", "记忆之光");
        }
    }

    private async Task OpenAsync()
    {
        try
        {
            var environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Entry.Root, ".local", "desktop-profile"));
            if (IsDisposed) return;
            startup.ShowStep(2, "正在初始化显示组件…");
            await view.EnsureCoreWebView2Async(environment);
            if (IsDisposed) return;
            startup.ShowStep(3, "正在连接本地记忆库…");
            origin = await Task.Run(() => ReadSession());
            if (IsDisposed) return;
            startup.ShowStep(4, "正在载入记忆界面…");
            var core = view.CoreWebView2;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsNonClientRegionSupportEnabled = true;
            core.NavigationStarting += (sender, e) => {
                Uri target;
                if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out target) || !IsLocal(target)) {
                    e.Cancel = true;
                    if (target != null) OpenExternal(target, e.IsUserInitiated);
                }
            };
            core.NewWindowRequested += (sender, e) => {
                e.Handled = true;
                Uri target;
                if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out target) || !e.IsUserInitiated) return;
                if (IsLocal(target)) core.Navigate(target.AbsoluteUri);
                else OpenExternal(target, true);
            };
            core.NavigationCompleted += (sender, e) => {
                if (e.IsSuccess && e.HttpStatusCode < 400) {
                    if (startup.Visible) {
                        startup.ShowStep(5, "记忆库已就绪");
                        startup.Visible = false;
                    }
                    view.Focus();
                }
                else if (e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled) {
                    ShowStartupError("本地页面加载失败，请关闭窗口后重新打开。");
                }
            };
            core.Navigate(origin.AbsoluteUri);
        }
        catch (Exception error)
        {
            if (IsDisposed) return;
            ShowStartupError(error is InvalidOperationException ? error.Message :
                "无法打开桌面窗口。请检查 Microsoft Edge WebView2 运行时是否已安装，以及项目目录是否可写。");
        }
    }
}
