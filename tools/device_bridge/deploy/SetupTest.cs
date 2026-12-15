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
    static readonly string Shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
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

    static string InstalledRoot() {
        string path = Microsoft.Win32.Registry.GetValue(
            @"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\TtsDeviceAgent",
            "ImagePath",null) as string;
        if (String.IsNullOrEmpty(path)) return null;
        var match=System.Text.RegularExpressions.Regex.Match(path.Trim('"'),
            @"^([A-Za-z]:\\.*?TtsDeviceAgent)\\versions\\[^\\]+\\agent\.exe$",
            System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        return match.Success ? match.Groups[1].Value : null;
    }

    static string Destination(string parent) {
        if (String.IsNullOrWhiteSpace(parent) || parent.IndexOfAny(Path.GetInvalidPathChars())>=0 ||
            !System.Text.RegularExpressions.Regex.IsMatch(parent,@"^[a-zA-Z]:\\"))
            throw new ArgumentException("请选择本机磁盘上的文件夹。");
        string dir=Path.GetFullPath(parent).TrimEnd('\\');
        if (dir.Length==2) dir+="\\";
        return String.Equals(Path.GetFileName(dir),"TtsDeviceAgent", StringComparison.OrdinalIgnoreCase)
            ? dir : Path.Combine(dir,"TtsDeviceAgent");
    }

    static string Run(string mode, string path, bool relocate=false) {
        path=Destination(path);
        if (!File.Exists(Shell))
            throw new Exception("未找到系统自带的 Windows PowerShell 5.1 x64，请联系管理员。");
        if (mode != "DryRun" && !Admin) throw new Exception("请以管理员身份运行安装程序。");
        string folder = Path.Combine(Admin ? Programs : Path.GetTempPath(), "TTS-Test-" + Guid.NewGuid().ToString("N"));
        if (Directory.Exists(folder)) throw new IOException("临时目录已存在。");
        Directory.CreateDirectory(folder);
        try {
            Extract(folder);
            var info = new ProcessStartInfo(Shell, "-NoLogo -NoProfile -NonInteractive -File \"" +
                Path.Combine(folder,"setup.ps1") + "\" -Mode " + mode + " -AllowDevelopment -InstallDir \"" + path + "\"" + (mode=="Apply"||mode=="Uninstall"?" -LaunchTray":"") + (relocate?" -Relocate":""));
            info.WorkingDirectory = folder;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardError = true;
            info.RedirectStandardOutput = true;
            info.StandardErrorEncoding = System.Text.Encoding.GetEncoding(System.Globalization.CultureInfo.CurrentCulture.TextInfo.OEMCodePage);
            // Do not inherit PowerShell 7 module paths or load user modules in the elevated installer.
            info.EnvironmentVariables["PSModulePath"] = Path.Combine(Path.GetDirectoryName(Shell),"Modules");
            using (var p = Process.Start(info)) {
                var output=p.StandardOutput.ReadToEndAsync();
                string error = p.StandardError.ReadToEnd();
                p.WaitForExit();
                if (p.ExitCode != 0) {
                    if (error.Contains("USER_CANCELLED")) throw new Exception("已取消操作。");
                    if (error.Contains("TRAY_IN_USE")) throw new Exception("其他桌面仍在运行设备助手，请退出该托盘后重试。");
                    if (error.Contains("INSTALL_FILES_BUSY")) throw new Exception("安装文件被占用，已停止卸载。请关闭使用该目录的程序后重试。");
                    if (error.Contains("UNINSTALL_CLEANUP_PENDING")) throw new Exception("服务已卸载，但部分文件仍被占用。请检查原安装目录中的 .uninstall- 文件夹。");
                    if (error.Contains("DESKTOP_ACCOUNT_UNKNOWN")) throw new Exception("无法确认桌面账户，请在目标用户的 Windows 桌面运行安装程序。");
                    if (error.Contains("WEBVIEW2_MISSING")) throw new Exception("请安装 Microsoft Edge WebView2 Evergreen x64 后重试。");
                    if (error.Contains("INSTALL_LOCATION_CONFLICT")) throw new Exception("安装位置已发生变化，请重新打开向导后确认目标目录。");
                    if (error.Contains("SOURCE_MISSING")) throw new Exception("找不到原安装文件，请先在原目录修复安装。");
                    if (error.Contains("INVALID_INSTALL_DIR") || error.Contains("LOCAL_NTFS_REQUIRED"))
                        throw new Exception("请选择本机 NTFS 固定磁盘下的有效目录，安装路径最长 135 个字符。");
                    if (error.Contains("UNTRUSTED_") || error.Contains("INSTALL_DIR_OCCUPIED"))
                        throw new Exception("目录已有文件、权限不安全或含重定向，请更换安装位置。");
                    if (error.Contains("PSSecurityException"))
                        throw new Exception("系统策略限制安装脚本运行，请联系管理员。");
                    throw new Exception(error.Length == 0 ? "安装脚本返回 " + p.ExitCode : error.Substring(0,Math.Min(error.Length,900)));
                }
                return output.Result.TrimEnd();
            }
        } finally {
            if (Directory.Exists(folder) && (File.GetAttributes(folder) & FileAttributes.ReparsePoint) == 0)
                Directory.Delete(folder,true);
        }
    }

    static string DesktopStatus(string output) {
        string last=output.Substring(output.LastIndexOf('\n')+1);
        bool declined=last.EndsWith(" NO_OPERATOR");
        if (declined) last=last.Substring(0,last.Length-" NO_OPERATOR".Length);
        string tray=last.StartsWith("TRAY_OK ",StringComparison.Ordinal)?"托盘已启动。":"未确认托盘启动，请打开安装版本目录的 tray.exe。";
        string pair=last.EndsWith(" SUBMITTED")?"已提交注册，请核对连接状态。":
            last.EndsWith(" SKIPPED")?"已跳过配对，可再次运行安装向导注册。":
            last.EndsWith(" PAIRED")?"":"配对窗口未打开，请重新运行向导。";
        return "安装成功。"+tray+pair+(declined?"未新增桌面账户授权。":"");
    }

    [STAThread]
    static int Main(string[] args) {
        string installed=InstalledRoot();
        string initial=installed ?? Path.Combine(Programs,"TtsDeviceAgent");
        if (args.Length==2 && args[0]=="--directory") {
            try { initial=Destination(System.Text.Encoding.UTF8.GetString(Convert.FromBase64String(args[1]))); }
            catch(Exception) { return 2; }
        } else if (args.Length != 0) {
            if ((args.Length != 2 && args.Length != 3) || args[0] != "--check" || args[1] != "--allow-development") return 2;
            try {
                string target = Destination(args.Length==3?args[2]:initial);
                Run("DryRun",target,installed!=null && !String.Equals(target,installed,StringComparison.OrdinalIgnoreCase));
                return 0;
            }
            catch (InvalidDataException) { return 3; }
            catch (Exception) { return 1; }
        }
        Application.EnableVisualStyles();
        var form = new Form { Text=Title, ClientSize=new Size(536,452), StartPosition=FormStartPosition.CenterScreen,
            MaximizeBox=false, FormBorderStyle=FormBorderStyle.FixedDialog, BackColor=Color.White,
            Font=new Font("Microsoft YaHei UI",10), AutoScaleMode=AutoScaleMode.Dpi };
        var header = new Label { Text="TTS ERP  /  安卓设备助手", Location=new Point(24,20),
            Size=new Size(490,40), Font=new Font("Microsoft YaHei UI",17,FontStyle.Bold), ForeColor=Color.FromArgb(24,52,94) };
        var intro = new Label { Text="Windows x64   ·   @VERSION@   ·   未签名，仅供授权隔离测试\n\n安装后台服务、登录托盘、ADB 和投屏组件。\n安装和卸载需要管理员权限，操作前请保存托盘设置。\n使用系统自带的 Windows PowerShell 5.1，需 WebView2 x64。",
            Location=new Point(26,67), Size=new Size(488,115) };
        var label=new Label {Text=installed==null?"安装位置（选择父目录）":"安装位置（可更换目录）",Location=new Point(26,182),Size=new Size(486,25)};
        var location=new TextBox {Text=initial,ReadOnly=true,Location=new Point(26,212),Size=new Size(387,30),BackColor=Color.White};
        var browse=new Button {Text="浏览…",Location=new Point(420,209),Size=new Size(88,33)};
        var reset=new LinkLabel {Text="恢复默认",Location=new Point(26,249),Size=new Size(85,25)};
        var hint=new Label { Text="选择新目录后可迁移，保留原文件和配对信息。", Location=new Point(114,249), Size=new Size(402,25), Visible=installed!=null };
        reset.Click+=(o,e)=>{location.Text=installed ?? Path.Combine(Programs,"TtsDeviceAgent");};
        browse.Click+=(o,e)=>{
            using(var picker=new FolderBrowserDialog { Description="选择安装位置，将使用其下的 TtsDeviceAgent 目录",SelectedPath=Path.GetDirectoryName(location.Text) }) {
                if(picker.ShowDialog(form)!=DialogResult.OK) return;
                try { location.Text=Destination(picker.SelectedPath); location.SelectionStart=location.Text.Length; location.ScrollToCaret(); }
                catch(Exception ex) {MessageBox.Show(ex.Message,Title);}
            }
        };
        var consent = new CheckBox { Text="我已核对文件来源及摘要，确认仅在测试机使用", Location=new Point(26,283),Size=new Size(490,32) };
        var status = new Label { Text="可先检查安装包和运行环境，不会安装服务。",Location=new Point(26,322), Size=new Size(488,58) };
        var check = new Button { Text="检查环境",Location=new Point(26,386),Size=new Size(108,40) };
        var remove = new Button { Text="卸载",Location=new Point(146,386),Size=new Size(90,40) };
        var install = new Button { Text="安装 / 更新",Location=new Point(365,386), Size=new Size(142,40), FlatStyle=FlatStyle.Flat,
            BackColor=Color.FromArgb(22,83,180), ForeColor=Color.White };
        form.Controls.AddRange(new Control[]{header,intro,label,location,browse,reset,hint,consent,status,check,remove,install});
        Func<bool> moving=()=>installed!=null && !String.Equals(location.Text,installed,StringComparison.OrdinalIgnoreCase);
        Action refreshLocation=()=>{
            reset.Text=installed==null?"恢复默认":"恢复原址";
            install.Text=moving()?"迁移并更新":"安装 / 更新";
            remove.Enabled=installed!=null && !moving();
        };
        location.TextChanged+=(o,e)=>refreshLocation();
        refreshLocation();
        bool busy=false;
        form.FormClosing += (o,e)=>{e.Cancel=busy;};
        EventHandler action=async (o,e)=>{
            if (!consent.Checked) { status.Text="请先核对文件并勾选测试版确认框。"; return; }
            string mode=o==check?"DryRun":o==remove?"Uninstall":"Apply";
            string destination=location.Text;
            if (mode!="DryRun" && !Admin) {
                if (MessageBox.Show("将以管理员身份重新打开向导，请再次确认操作。",Title,MessageBoxButtons.OKCancel)!=DialogResult.OK) return;
                try {
                    Process.Start(new ProcessStartInfo(Application.ExecutablePath,"--directory "+Convert.ToBase64String(System.Text.Encoding.UTF8.GetBytes(destination))){Verb="runas",UseShellExecute=true});
                    form.Close();
                } catch(Exception ex){status.Text=ex.Message;}
                return;
            }
            if (mode=="Apply" && moving() && MessageBox.Show(form,
                "将切换设备助手的安装位置，服务会短暂中断。请保存托盘中的修改。\n\n原位置："+installed+
                "\n新位置："+destination+"\n\n原目录文件保留为备份，配对和设置不变。确认继续？",Title,
                MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes) return;
            if (mode=="Uninstall" && MessageBox.Show("停止并卸载本机设备助手的所有版本？将保留身份及数据。",Title,MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)!=DialogResult.Yes) return;
            browse.Enabled=reset.Enabled=false;
            busy=true;
            check.Enabled=install.Enabled=remove.Enabled=consent.Enabled=false;
            status.Text=mode=="Apply"?"正在安装。若本机尚未配对，请在弹出的注册窗口中操作。":"处理中，请稍候…";
            try {
                bool relocate=moving() && mode!="Uninstall";
                string result=await Task.Run(()=>Run(mode,destination,relocate));
                if (mode!="DryRun") {
                    installed=InstalledRoot();
                    hint.Visible=installed!=null;
                    if (installed!=null) location.Text=installed;
                    label.Text=installed==null?"安装位置（选择父目录）":"安装位置（可更换目录）";
                }
                status.Text=mode=="DryRun"?"基础检查通过。实际服务启动仍需安装验证。":mode=="Uninstall"?"已卸载，保留本机身份。":DesktopStatus(result);
            } catch(Exception ex) {
                status.Text="操作未完成。";
                MessageBox.Show(ex.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Error);
            } finally {
                browse.Enabled=reset.Enabled=true;
                busy=false;
                check.Enabled=install.Enabled=consent.Enabled=true;
                refreshLocation();
            }
        };
        check.Click+=action; install.Click+=action; remove.Click+=action;
        Application.Run(form);
        return 0;
    }
}
