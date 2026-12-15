using System;
using System.IO;
using System.IO.Compression;
using System.Drawing;
using System.Diagnostics;
using System.Reflection;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Windows.Forms;
using System.Threading.Tasks;

[assembly: AssemblyTitle("TTS ERP 设备助手 · 内部测试安装向导")]
[assembly: AssemblyProduct("TTS ERP Device Agent TEST")]
[assembly: AssemblyVersion("@VERSION@.0")]

internal static class SetupTest {
    const string Title = "TTS ERP 设备助手  @VERSION@   ·   内部测试版";
    static readonly string Programs = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
    static readonly string Shell = Path.Combine(Programs, @"PowerShell\7\pwsh.exe");
    static bool Admin {
        get { return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator); }
    }

    static void Extract(string folder) {
        using (var raw = Assembly.GetExecutingAssembly().GetManifestResourceStream("agent.zip"))
        using (var sha = SHA256.Create()) {
            if (BitConverter.ToString(sha.ComputeHash(raw)).Replace("-", "") != "@HASH@")
                throw new InvalidDataException("内置安装包校验失败，请重新获取文件。");
            raw.Position = 0;
            using (var zip = new ZipArchive(raw, ZipArchiveMode.Read)) {
                foreach (var item in zip.Entries) {
                    string name = item.FullName;
                    if (!System.Text.RegularExpressions.Regex.IsMatch(name, @"\A[A-Za-z0-9_+./-]+\z") ||
                        name.Contains("..") || name.StartsWith("/") || name.Contains("//"))
                        throw new InvalidDataException("安装包路径异常。");
                    string path = Path.GetFullPath(Path.Combine(folder, name));
                    if (!path.StartsWith(folder + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("安装包路径越界。");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                    using (var input = item.Open()) input.CopyTo(output);
                }
            }
        }
        if (!File.Exists(Path.Combine(folder,"DEVELOPMENT"))) throw new InvalidDataException("需要内部测试包。");
    }

    static void Run(string mode) {
        if (!File.Exists(Shell) || FileVersionInfo.GetVersionInfo(Shell).FileMinorPart < 2)
            throw new Exception("请先安装 Microsoft PowerShell 7.2 或更高版本的 7.x x64（默认安装路径）。");
        if (mode != "DryRun" && !Admin) throw new Exception("请以管理员身份运行安装程序。");
        string folder = Path.Combine(Admin ? Programs : Path.GetTempPath(), "TTS-Test-" + Guid.NewGuid().ToString("N"));
        if (Directory.Exists(folder)) throw new IOException("临时目录已存在。");
        Directory.CreateDirectory(folder);
        try {
            Extract(folder);
            var info = new ProcessStartInfo(Shell, "-NoLogo -NoProfile -NonInteractive -File \"" +
                Path.Combine(folder,"setup.ps1") + "\" -Mode " + mode + " -AllowDevelopment");
            info.WorkingDirectory = folder;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardError = true;
            info.StandardErrorEncoding = System.Text.Encoding.UTF8;
            using (var p = Process.Start(info)) {
                string error = p.StandardError.ReadToEnd();
                p.WaitForExit();
                if (p.ExitCode != 0) {
                    if (error.Contains("WEBVIEW2_MISSING")) throw new Exception("请安装 Microsoft Edge WebView2 Evergreen x64 后重试。");
                    throw new Exception(error.Length == 0 ? "安装脚本返回 " + p.ExitCode : error.Substring(0,Math.Min(error.Length,900)));
                }
            }
        } finally {
            if (Directory.Exists(folder) && (File.GetAttributes(folder) & FileAttributes.ReparsePoint) == 0)
                Directory.Delete(folder,true);
        }
    }

    [STAThread]
    static int Main(string[] args) {
        if (args.Length != 0) {
            if (args.Length != 2 || args[0] != "--check" || args[1] != "--allow-development") return 2;
            try { Run("DryRun"); return 0; }
            catch (InvalidDataException) { return 3; }
            catch (Exception) { return 1; }
        }
        Application.EnableVisualStyles();
        var form = new Form { Text=Title, ClientSize=new Size(536,382), StartPosition=FormStartPosition.CenterScreen,
            MaximizeBox=false, FormBorderStyle=FormBorderStyle.FixedDialog, BackColor=Color.White,
            Font=new Font("Microsoft YaHei UI",10), AutoScaleMode=AutoScaleMode.Dpi };
        var header = new Label { Text="TTS ERP  /  安卓设备助手", Location=new Point(24,20),
            Size=new Size(490,40), Font=new Font("Microsoft YaHei UI",17,FontStyle.Bold), ForeColor=Color.FromArgb(24,52,94) };
        var intro = new Label { Text="Windows x64   ·   @VERSION@   ·   未签名，仅供授权隔离测试\n\n安装后台服务、登录托盘、ADB 和投屏组件。\n安装及卸载需要管理员权限，请先退出已有托盘。\n依赖 PowerShell 7.2+ 和 WebView2 x64。\n安装位置："+Path.Combine(Programs,"TtsDeviceAgent"),
            Location=new Point(26,67), Size=new Size(488,142) };
        var consent = new CheckBox { Text="我已核对文件来源及摘要，确认仅在测试机使用", Location=new Point(26,215),Size=new Size(490,32) };
        var status = new Label { Text="可先检查安装包和运行环境，不会安装服务。",Location=new Point(26,260), Size=new Size(488,42) };
        var check = new Button { Text="检查环境",Location=new Point(26,316),Size=new Size(108,40) };
        var remove = new Button { Text="卸载",Location=new Point(146,316),Size=new Size(90,40) };
        var install = new Button { Text="安装 / 更新",Location=new Point(365,316), Size=new Size(142,40), FlatStyle=FlatStyle.Flat,
            BackColor=Color.FromArgb(22,83,180), ForeColor=Color.White };
        form.Controls.AddRange(new Control[]{header,intro,consent,status,check,remove,install});
        bool busy=false;
        form.FormClosing += (o,e)=>{e.Cancel=busy;};
        EventHandler action=async (o,e)=>{
            if (!consent.Checked) { status.Text="请先核对文件并勾选测试版确认框。"; return; }
            string mode=o==check?"DryRun":o==remove?"Uninstall":"Apply";
            if (mode!="DryRun" && !Admin) {
                if (MessageBox.Show("将以管理员身份重新打开向导，请再次确认操作。",Title,MessageBoxButtons.OKCancel)!=DialogResult.OK) return;
                try {
                    Process.Start(new ProcessStartInfo(Application.ExecutablePath){Verb="runas",UseShellExecute=true});
                    form.Close();
                } catch(Exception ex){status.Text=ex.Message;}
                return;
            }
            if (mode=="Uninstall" && MessageBox.Show("停止并卸载本机设备助手的所有版本？将保留身份及数据。",Title,MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)!=DialogResult.Yes) return;
            busy=true;
            check.Enabled=install.Enabled=remove.Enabled=consent.Enabled=false;
            status.Text="处理中，请稍候…";
            try {
                await Task.Run(()=>Run(mode));
                status.Text=mode=="DryRun"?"基础检查通过。实际服务启动仍需安装验证。":mode=="Uninstall"?"已卸载，保留本机身份。":"安装成功。请重新登录 Windows 启动托盘，再进行配对。";
            } catch(Exception ex) {
                status.Text="操作未完成。";
                MessageBox.Show(ex.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Error);
            } finally {
                busy=false;
                check.Enabled=install.Enabled=remove.Enabled=consent.Enabled=true;
            }
        };
        check.Click+=action; install.Click+=action; remove.Click+=action;
        Application.Run(form);
        return 0;
    }
}
