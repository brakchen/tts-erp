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

    static string Run(string mode, string path, bool relocate=false, bool open=false, bool login=true) {
        path=Destination(path);
        if (!File.Exists(Shell))
            throw new Exception("未找到系统自带的 Windows PowerShell 5.1 x64，请联系管理员。");
        if (mode != "DryRun" && !Admin) throw new Exception("请以管理员身份运行安装程序。");
        string folder = Path.Combine(Admin ? Programs : Path.GetTempPath(), "TTS-Test-" + Guid.NewGuid().ToString("N"));
        if (Directory.Exists(folder)) throw new IOException("临时目录已存在。");
        Directory.CreateDirectory(folder);
        try {
            Extract(folder);
            // Only the signed release uses a process-scoped policy. Group Policy still takes precedence.
            var info = new ProcessStartInfo(Shell, "-NoLogo -NoProfile -NonInteractive @POLICY@-File \"" +
                Path.Combine(folder,"setup.ps1") + "\" -Mode " + mode + " -AllowDevelopment -InstallDir \"" + path + "\"" + (mode=="Apply"||mode=="Uninstall"?" -LaunchTray":"") + (relocate?" -Relocate":"") + (open?" -OpenWindow":"") + (!login?" -NoLoginTray":""));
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
                    if (error.Contains("INSTALL_LOCATION_CONFLICT")) throw new Exception("安装位置已发生变化，请重新打开向导后确认目标目录。");
                    if (error.Contains("SOURCE_MISSING")) throw new Exception("找不到原安装文件，请先在原目录修复安装。");
                    if (error.Contains("INVALID_INSTALL_DIR") || error.Contains("LOCAL_NTFS_REQUIRED"))
                        throw new Exception("请选择本机 NTFS 固定磁盘下的有效目录，安装路径最长 135 个字符。");
                    if (error.Contains("UNTRUSTED_") || error.Contains("INSTALL_DIR_OCCUPIED"))
                        throw new Exception("目录已有文件、权限不安全或含重定向，请更换安装位置。");
                    if (error.Contains("PSSecurityException") ||
                        (error.Contains("SecurityError") && error.Contains("UnauthorizedAccess")))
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

    static int Perform(string mode, string target, bool move, bool open, bool login) {
        try {
            string result=Run(mode,target,move,open,login);
            if (mode=="Apply" && !result.EndsWith("TRAY_OK")) return 3;
            return 0;
        } catch (Exception ex) {
            MessageBox.Show(ex.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Warning);
            return 1;
        }
    }
    static int Execute(string mode,string target,bool move,bool open,bool login) {
        if (Admin) return Perform(mode,target,move,open,login);
        string path=Convert.ToBase64String(System.Text.Encoding.UTF8.GetBytes(target));
        string flags=(move?"1":"0")+(open?"1":"0")+(login?"1":"0");
        using(var proc=Process.Start(new ProcessStartInfo(Application.ExecutablePath,
            "--perform "+mode+" "+flags+" "+path){Verb="runas",UseShellExecute=true})) {
            proc.WaitForExit();
            return proc.ExitCode;
        }
    }
    [STAThread]
    static int Main(string[] args) {
        string installed=InstalledRoot();
        string initial=installed ?? Path.Combine(Programs,"TtsDeviceAgent");
        if(args.Length==4 && args[0]=="--perform" && Admin &&
            (args[1]=="Apply"||args[1]=="Uninstall") &&
            System.Text.RegularExpressions.Regex.IsMatch(args[2],"^[01]{3}$")) {
            string target;
            try {target=Destination(System.Text.Encoding.UTF8.GetString(Convert.FromBase64String(args[3])));}
            catch(Exception){return 2;}
            if(args[1]=="Uninstall" && !String.Equals(target,installed,StringComparison.OrdinalIgnoreCase)) return 2;
            return Perform(args[1],target,args[2][0]=='1',args[2][1]=='1',args[2][2]=='1');
        }
        if(args.Length!=0){
            if ((args.Length != 2 && args.Length != 3) || args[0] != "--check" || args[1] != "--allow-development") return 2;
            try {
                string target=Destination(args.Length==3?args[2]:initial);
                Run("DryRun",target,installed!=null && !String.Equals(target,installed,StringComparison.OrdinalIgnoreCase));
                return 0;
            } catch(Exception){return 1;}
        }
        Application.EnableVisualStyles();
        var form = new Form { Text=Title, ClientSize=new Size(536,452), StartPosition=FormStartPosition.CenterScreen,
            MaximizeBox=false, FormBorderStyle=FormBorderStyle.FixedDialog, BackColor=Color.White,
            Font=new Font("Microsoft YaHei UI",10), AutoScaleMode=AutoScaleMode.Dpi };
        var header = new Label { Text="TTS ERP  /  安卓设备助手", Location=new Point(24,20),
            Size=new Size(490,40), Font=new Font("Microsoft YaHei UI",17,FontStyle.Bold), ForeColor=Color.FromArgb(24,52,94) };
        string version=null;
        if(installed!=null){
            string image=Microsoft.Win32.Registry.GetValue(@"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\TtsDeviceAgent","ImagePath","") as string;
            if(!String.IsNullOrEmpty(image))version=Path.GetFileName(Path.GetDirectoryName(image.Trim('"'))).Split('-')[0];
        }
        var intro = new Label { Text=(version==null?"Windows x64   ·   @VERSION@":"已安装 "+version+"     /     本次 @VERSION@")+
            "\n\n安装后台服务及投屏组件，服务开机自动运行。\n当前桌面用户可查看设备、暂停和断开远控。\n未签名内部测试版，请核对来源和摘要后仅在测试机使用。",
            Location=new Point(26,67),Size=new Size(490,112)};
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
        bool autoLogin=installed==null || Microsoft.Win32.Registry.GetValue(
            @"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\Run","TtsDeviceAgent",null)!=null;
        var login=new CheckBox{Text="登录后启动托盘",Checked=autoLogin,Location=new Point(26,279),Size=new Size(190,32)};
        var open=new CheckBox{Text="完成后打开设备助手",Checked=true,Location=new Point(224,279),Size=new Size(260,32)};
        var status=new Label{Text="将自动检查安装环境。",Location=new Point(26,318),Size=new Size(488,40)};
        var progress=new ProgressBar{Location=new Point(28,358),Size=new Size(480,5),Visible=false,Style=ProgressBarStyle.Marquee};
        var remove=new Button{Text="卸载",Location=new Point(26,386),Size=new Size(86,40),Visible=installed!=null};
        var install=new Button{Location=new Point(365,386),Size=new Size(142,40),FlatStyle=FlatStyle.Flat,
            BackColor=Color.FromArgb(22,83,180),ForeColor=Color.White};
        form.Controls.AddRange(new Control[]{header,intro,label,location,browse,reset,hint,login,open,status,progress,remove,install});
        Func<bool> moving=()=>installed!=null && !String.Equals(location.Text,installed,StringComparison.OrdinalIgnoreCase);
        Action update=()=>{
            reset.Text=installed==null?"恢复默认":"恢复原址";
            install.Text=moving()?"迁移并更新":installed==null?"立即安装":version=="@VERSION@"?"修复安装":"立即更新";
            remove.Enabled=!moving();
        };
        location.TextChanged+=(o,e)=>update();
        update();
        bool busy=false;
        form.FormClosing+=(o,e)=>{e.Cancel=busy;};
        EventHandler action=async (o,e)=>{
            if(busy)return;
            bool uninstall=o==remove,move=moving(),show=open.Checked,auto=login.Checked;
            string target=location.Text;
            if(move && MessageBox.Show(form,"迁移到 "+target+"？原目录保留备份，配对和设置不变。",Title,
                MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)return;
            if(uninstall && MessageBox.Show(form,"卸载设备助手？本机身份与配置将保留。",Title,
                MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)return;
            busy=progress.Visible=true;
            install.Enabled=remove.Enabled=login.Enabled=open.Enabled=browse.Enabled=reset.Enabled=false;
            status.Text=uninstall?"正在卸载…":"正在检查环境并安装，请稍候…";
            bool done=false;
            try {
                int result=await Task.Run(()=>Execute(uninstall?"Uninstall":"Apply",target,move,show,auto));
                done=result==0 || result==3;
                if(result==3)MessageBox.Show(form,"服务已安装，托盘启动未确认。请打开安装目录中的 tray.exe。",Title);
                if(!done)status.Text="操作未完成，可重试。";
            } catch(System.ComponentModel.Win32Exception ex){
                status.Text=ex.NativeErrorCode==1223?"已取消管理员授权。":ex.Message;
            } catch(Exception ex){status.Text=ex.Message;}
            finally {
                busy=progress.Visible=false;
                install.Enabled=login.Enabled=open.Enabled=browse.Enabled=reset.Enabled=true;
                update();
            }
            if(done)form.Close();
        };
        install.Click+=action; remove.Click+=action;
        form.AcceptButton=install;
        Application.Run(form);
        return 0;
    }
}
