using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal sealed class Setup {
    const string Identity="OptiCue.Windows.x64.1";
#if QA
    const string Registration=@"Software\OptiCueSetupLab\2.2.1";
#else
    const string Registration=@"Software\Microsoft\Windows\CurrentVersion\Uninstall\OptiCue";
#endif
    const string UvUrl="https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip";
    const string UvHash="4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f";
    const string Python="3.13.18";
    public Action<int,string,string> Progress=delegate {};
    readonly object sync=new object();
    readonly string root;
    string At(string rel) { return Path.Combine(root,rel); }
    public string LogPath {get;private set;}
    string Marker {get {return At(".opticue-install");}}
    string State {get {return At(".opticue-installed");}}
    string Manager {get {return At("OptiCue-Setup.exe");}}
    bool Owned { get {return File.Exists(Marker) && File.ReadAllText(Marker)==Identity;}}
    public bool Started {get {return Owned && (File.Exists(State)||Directory.Exists(At(".runtime")));}}
    public bool Exists {get {return Started && File.Exists(State);}}
    public bool IncludesAI {get {return Exists && File.ReadAllText(State).StartsWith("AI\n");}}
    public Setup() {
#if QA
        root=Lab.DirectoryPath;
        LogPath=Path.Combine(Path.GetDirectoryName(root),"setup.log");
#else
        var local=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        root=Path.Combine(local,@"Programs\OptiCue");
        LogPath=Path.Combine(local,@"OptiCue\Setup\setup.log");
#endif
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
    }
    void Log(string line) {
        lock(sync) {
            Directory.CreateDirectory(Path.GetDirectoryName(LogPath));
            string safe=Regex.Replace(line,@"(?i)https?://[^\s]+","[download]");
            if (Regex.IsMatch(safe,@"(?i)authorization|bearer|password|secret|_token|api.key")) return;
            safe=safe.Replace(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),"%USERPROFILE%");
            File.AppendAllText(LogPath,DateTime.Now.ToString("s")+" "+safe+Environment.NewLine);
        }
    }
    static void NoLink(string path) {
        if ((Directory.Exists(path)||File.Exists(path)) && (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0)
            throw new IOException("Setup cannot use a redirected installation folder.");
    }
    void Validate() {
        if(!Environment.Is64BitOperatingSystem || Environment.OSVersion.Version.Major<10)
            throw new Exception("OptiCue needs 64-bit Windows 10 or later.");
        NoLink(root);
        if(Directory.Exists(root) && !Owned && Directory.EnumerateFileSystemEntries(root).Any())
            throw new IOException("The destination already contains files from another installation. Your files were left alone.");
        foreach(string d in new[]{".runtime",".venv",".venv-cohere","ollama","ffmpeg","app","speech_server","output","output/demo","app/static"}) NoLink(At(d));
        using(var key=Registry.CurrentUser.OpenSubKey(Registration)){
            if(key!=null && !string.Equals(key.GetValue("InstallLocation") as string,root,StringComparison.OrdinalIgnoreCase))
                throw new IOException("The Windows entry belongs to another installation. No changes were made.");
        }
        foreach(string name in new[]{"OptiCue","pythonw","python","ollama","ffmpeg","ffprobe","uv"}) {
            foreach(var p in Process.GetProcessesByName(name)) {
                string path=null;
                using(p){try{path=p.MainModule.FileName;}catch{}}
                if(path!=null && path.StartsWith(root+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Close the installed OptiCue window and wait for its services to stop, then try again.");
            }
        }
    }
    static string Quote(string s) {return "\""+s+"\"";}
    void Download(string url,string file,string expected,CancellationToken token) {
        if(File.Exists(file) && expected!=null && Digest(file)==expected) return;
        var req=(HttpWebRequest)WebRequest.Create(url);
        req.UserAgent="OptiCue-Setup/2.2"; req.Timeout=45000;req.ReadWriteTimeout=45000;
        using(token.Register(req.Abort))
        using(var response=req.GetResponse()) {
            if(response.ResponseUri.Scheme!="https") throw new Exception("The download did not use HTTPS.");
            using(var input=response.GetResponseStream())
            using(var output=File.Create(file)) {
                var bytes=new byte[1024*128]; int n;
                while((n=input.Read(bytes,0,bytes.Length))>0) {
                    token.ThrowIfCancellationRequested();output.Write(bytes,0,n);
                }
            }
        }
        if(expected!=null && Digest(file)!=expected) throw new Exception("Downloaded file failed verification. Check your connection and retry.");
    }
    static string Digest(string file) {
        using(var hash=SHA256.Create()) using(var f=File.OpenRead(file))
            return BitConverter.ToString(hash.ComputeHash(f)).Replace("-","").ToLowerInvariant();
    }
    static bool HasWebView() {
        const string key=@"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";
        foreach(var hive in new[]{RegistryHive.LocalMachine,RegistryHive.CurrentUser})
        foreach(var view in new[]{RegistryView.Registry32,RegistryView.Registry64})
        using(var baseKey=RegistryKey.OpenBaseKey(hive,view))
        using(var k=baseKey.OpenSubKey(key)) {
            Version v;
            if(k!=null && Version.TryParse(k.GetValue("pv") as string,out v) && v.Major>0) return true;
        }
        return false;
    }
    static void VerifyMicrosoft(string file) {
        var shell=Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe");
        var check=new ProcessStartInfo(shell,"-NoProfile -NonInteractive -Command \"& { $s=Get-AuthenticodeSignature -LiteralPath $env:OPTICUE_RUNTIME; if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation,') { exit 1 } }\"")
            {UseShellExecute=false,CreateNoWindow=true};
        check.EnvironmentVariables["OPTICUE_RUNTIME"]=file;
        using(var p=Process.Start(check)){p.WaitForExit();if(p.ExitCode!=0) throw new Exception("Could not verify the Microsoft runtime publisher.");}
    }
    void MicrosoftRuntime(string name,string url,string args,CancellationToken token) {
        var file=At(@".runtime\"+name+".exe");
        Download(url,file,null,token); VerifyMicrosoft(file);
        using(var p=Process.Start(new ProcessStartInfo(file,args){UseShellExecute=true,WindowStyle=ProcessWindowStyle.Hidden})) {
            p.WaitForExit();
            if(p.ExitCode==3010) throw new Exception("Windows must restart to complete the runtime update. Restart, then open setup again.");
            if(p.ExitCode!=0) throw new Exception("Microsoft "+name+" installation was interrupted. Please try again.");
        }
        File.Delete(file);
    }
    void Run(string file,string args,string task,CancellationToken token) {
        token.ThrowIfCancellationRequested();
        var info=new ProcessStartInfo(file,args){WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,
            StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8,RedirectStandardOutput=true,RedirectStandardError=true};
        var e=info.EnvironmentVariables;
        foreach(string k in new[]{"VIRTUAL_ENV","PYTHONPATH","PYTHONHOME","CONDA_PREFIX","UV_INDEX","UV_INDEX_URL","UV_DEFAULT_INDEX","UV_EXTRA_INDEX_URL","UV_FIND_LINKS","UV_CONFIG_FILE","UV_PROJECT_ENVIRONMENT","UV_INSECURE_HOST","UV_NO_VERIFY_HASHES"})e.Remove(k);
        e["UV_PYTHON_INSTALL_DIR"]=At(@".runtime\python");
        e["UV_PYTHON_BIN_DIR"]=At(@".runtime\bin");
        e["UV_CACHE_DIR"]=At(@".runtime\cache");
        e["UV_NO_PROGRESS"]="1";e["UV_NO_CONFIG"]="1";e["UV_HTTP_TIMEOUT"]="120";
        e["PYTHONIOENCODING"]="utf-8";e["PYTHONUTF8"]="1";
        string stop=At(@".runtime\stop"),message=null;
        Log(task);
        using(var child=new Process{StartInfo=info}) {
            DataReceivedEventHandler receive=delegate(object sender,DataReceivedEventArgs evt) {
                if(String.IsNullOrEmpty(evt.Data))return;
                var bits=evt.Data.Split(new[]{'|'},4);
                int percent;
                if(bits.Length==4 && bits[0]=="STEP" && Int32.TryParse(bits[1],out percent)) Progress(percent,bits[2],bits[3]);
                else if(bits[0]=="ERROR" && bits.Length>=2) message=bits[1];
                else Log(evt.Data);
            };
            child.OutputDataReceived+=receive;child.ErrorDataReceived+=receive;
            child.Start();child.BeginOutputReadLine();child.BeginErrorReadLine();
            var elapsed=Stopwatch.StartNew();
            while(!child.WaitForExit(300)){
                if(token.IsCancellationRequested && !File.Exists(stop)) File.WriteAllText(stop,"stop");
                if(token.IsCancellationRequested && file.EndsWith("uv.exe",StringComparison.OrdinalIgnoreCase)) {
                    try{ child.Kill(); }catch(InvalidOperationException){}
                }
                if(elapsed.Elapsed.TotalHours>4) { child.Kill(); throw new Exception(task+" timed out. Check your connection and retry.");}
            }
            child.WaitForExit(); token.ThrowIfCancellationRequested();
            if(child.ExitCode!=0) throw new Exception(message??task+" failed. Check your connection and retry.");
        }
    }
    static void Clean(string path) {
        if(!Directory.Exists(path))return;
        if((File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0) { Directory.Delete(path);return; }
        foreach(string f in Directory.GetFiles(path)) File.Delete(f);
        foreach(string sub in Directory.GetDirectories(path)) Clean(sub);
        Directory.Delete(path);
    }
    static void Exchange(string from,string to) {
        NoLink(to);
        if(!File.Exists(to))File.Move(from,to);
        else File.Replace(from,to,null);
    }
    const string Notices = "THIRD_PARTY_NOTICES.txt";
    public void ShowNotices() {
        var file = At(Notices);
        NoLink(file);
        if (!File.Exists(file)) throw new IOException("Run Repair to restore the third-party notices.");
        Process.Start(new ProcessStartInfo(file) { UseShellExecute = true });
    }
    static bool Allowed(string name) {
        if (name == Notices) return true;
        return Regex.IsMatch(name,@"^(OptiCue\.exe|\.env\.example|output/demo/OptiCue-demo\.mp4|(app|speech_server)/[\w-]+\.py|app/static/[\w.-]+\.(js|html|css))$");
    }
    List<string> Extract(string staging) {
        var items=new List<string>();
        using(var data=Assembly.GetExecutingAssembly().GetManifestResourceStream("Payload"))
        using(var archive=new ZipArchive(data,ZipArchiveMode.Read)){
            foreach(var entry in archive.Entries) {
                var name=entry.FullName;
                if(!Allowed(name) && !Regex.IsMatch(name,@"^installer/[\w-]+\.(lock|py)$"))throw new Exception("Unexpected installer resource.");
                var target=Path.Combine(staging,name);
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                entry.ExtractToFile(target);
                if(Allowed(name))items.Add(name);
            }
        }
        if(!items.Contains(Notices)||!items.Contains("OptiCue.exe")||!items.Contains("app/main.py"))throw new Exception("Incomplete setup package.");
        return items;
    }
    public void Install(bool ai,CancellationToken token) {
        Validate(); ai=ai||IncludesAI;
        Directory.CreateDirectory(root);
        if(!Owned) File.WriteAllText(Marker,Identity);
        Directory.CreateDirectory(Path.GetDirectoryName(LogPath));File.WriteAllText(LogPath,"");
        try {
            string runtime=At(".runtime"), stage=At(@".runtime\incoming");
            Directory.CreateDirectory(runtime);
            File.Delete(Path.Combine(runtime,"stop"));
            Progress(2,"Checking Windows components","No changes are made to other Python installations.");
            if(!HasWebView()) {
                MicrosoftRuntime("WebView2","https://go.microsoft.com/fwlink/p/?LinkId=2124703","/silent /install",token);
                if(!HasWebView())throw new Exception("WebView2 is required. Restart Windows and run setup again.");
            }
            if(!File.Exists(Path.Combine(Environment.SystemDirectory,"vcruntime140_1.dll")) ||
                !File.Exists(Path.Combine(Environment.SystemDirectory,"msvcp140.dll")))
                MicrosoftRuntime("VCRedist","https://aka.ms/vs/17/release/vc_redist.x64.exe","/install /quiet /norestart",token);
            Progress(5,"Preparing the Windows app","Checking the packaged desktop client and subtitle service.");
            Clean(stage);Directory.CreateDirectory(stage);
            List<string> items=Extract(stage);
            // Allow retry after an interrupted copy, but preserve unrelated files on upgrade.
            NoLink(At(Notices));
            if (File.Exists(At(Notices)) && (!Exists || !File.ReadAllLines(State).Skip(1).Contains(Notices))
                    && Digest(At(Notices)) != Digest(Path.Combine(stage, Notices)))
                throw new IOException("Move the existing " + Notices + " out of the OptiCue folder and try again.");
            string zip=Path.Combine(runtime,"uv.zip"),uv=Path.Combine(runtime,"uv.exe");
            Progress(8,"Downloading the Python installer","Checking the download against its published SHA-256 checksum.");
            Download(UvUrl,zip,UvHash,token);
            using(var z=ZipFile.OpenRead(zip))z.GetEntry("uv.exe").ExtractToFile(uv,true);
            Progress(12,"Installing Python 3.13","Setting up an isolated environment for OptiCue.");
            Run(uv,"python install "+Python+" --no-bin --no-registry --no-progress --no-config","Python download",token);
            string python=Path.Combine(runtime,@"python\cpython-"+Python+@"-windows-x86_64-none\python.exe");
            if(!File.Exists(python))throw new Exception("The Python runtime could not be verified.");
            Run(python,"-I -X utf8 "+Quote(Path.Combine(stage,@"installer\resources_setup.py"))+(ai?" --ai":""),"Setting up subtitle tools",token);
            token.ThrowIfCancellationRequested();
            Progress(96,"Finishing installation","Your existing settings, jobs and exported subtitles are preserved.");
            foreach(string name in items) {
                string dst=At(name);Directory.CreateDirectory(Path.GetDirectoryName(dst));
                if(name.StartsWith("output/") && File.Exists(dst))continue;
                Exchange(Path.Combine(stage,name),dst);
            }
            if(!File.Exists(At(".env")))File.Copy(At(".env.example"),At(".env"));
            if(!String.Equals(Application.ExecutablePath,Manager,StringComparison.OrdinalIgnoreCase)) {
                string copy=Path.Combine(stage,"setup-copy.exe");File.Copy(Application.ExecutablePath,copy);Exchange(copy,Manager);
            }
            Register();
            File.WriteAllText(State+".tmp",(ai?"AI":"Core")+"\n"+String.Join("\n",items));Exchange(State+".tmp",State);
            Clean(stage); Log("Installation completed.");
        } catch(Exception e) {Log(e.Message);throw;}
    }
    IEnumerable<string> LinkFolders() {
#if QA
        yield return Path.Combine(Path.GetDirectoryName(root),"Shortcuts");
#else
        yield return Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        yield return Environment.GetFolderPath(Environment.SpecialFolder.Programs);
#endif
    }
    void Shortcuts(bool remove) {
        dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        foreach(string folder in LinkFolders()) {
            if(String.IsNullOrWhiteSpace(folder))continue;
            if(!remove)Directory.CreateDirectory(folder);
            foreach(string name in new[]{"OptiCue.lnk","OptiCue (installed).lnk"}) {
                string file=Path.Combine(folder,name);
                if(remove && !File.Exists(file))continue;
                dynamic link=shell.CreateShortcut(file);
                if(File.Exists(file) && !String.Equals((string)link.TargetPath,At("OptiCue.exe"),StringComparison.OrdinalIgnoreCase))continue;
                if(remove) {File.Delete(file);continue;}
                link.TargetPath=At("OptiCue.exe");link.WorkingDirectory=root;
                link.IconLocation=At("OptiCue.exe")+",0";link.Description="OptiCue";link.Save();break;
            }
        }
    }
    void Register() {
        Shortcuts(false);
        using(var k=Registry.CurrentUser.CreateSubKey(Registration)){
            k.SetValue("DisplayName","OptiCue");k.SetValue("Publisher","OptiCue");
            k.SetValue("DisplayVersion","2.2.1");k.SetValue("DisplayIcon",At("OptiCue.exe"));
            k.SetValue("InstallLocation",root);k.SetValue("UninstallString",Quote(Manager));
            k.SetValue("NoModify",1,RegistryValueKind.DWord);
        }
    }
    public void Uninstall() {
        Validate();
        if(!Exists)throw new Exception("This copy of OptiCue is not installed.");
        Progress(5,"Removing the desktop and local tools","Keeping your settings, job data, exports and shared models.");
        var entries=File.ReadAllLines(State).Skip(1).ToArray();
        if(entries.Any(name=>!Allowed(name)))throw new Exception("The setup record is damaged. Repair OptiCue first.");
        foreach(var sub in new[]{@".venv-cohere",".venv","ollama","ffmpeg",".runtime"}) Clean(At(sub));
        Progress(85,"Removing shortcuts","Finishing up.");
        foreach(var name in entries) {
            if(name.StartsWith("output/") && File.Exists(At(name))) {
                using(var data=Assembly.GetExecutingAssembly().GetManifestResourceStream("Payload"))
                using(var archive=new ZipArchive(data,ZipArchiveMode.Read))
                using(var hash=SHA256.Create())
                using(var original=archive.GetEntry(name).Open())
                    if(BitConverter.ToString(hash.ComputeHash(original)).Replace("-","").ToLowerInvariant()!=Digest(At(name)))continue;
            }
            File.Delete(At(name));
        }
        foreach(var sub in new[]{"app/__pycache__","speech_server/__pycache__"})Clean(At(sub));
        foreach(var sub in new[]{"app/static","app","speech_server","output/demo","output"})
            if(Directory.Exists(At(sub))&&!Directory.EnumerateFileSystemEntries(At(sub)).Any())Directory.Delete(At(sub));
        Shortcuts(true);
        if(String.Equals(Application.ExecutablePath,Manager,StringComparison.OrdinalIgnoreCase)) {
            // A running executable can be renamed on the same volume but not deleted.
            var dir=Path.GetTempPath();
            if(!String.Equals(Path.GetPathRoot(dir),Path.GetPathRoot(root),StringComparison.OrdinalIgnoreCase)) dir=root;
            File.Move(Manager,Path.Combine(dir,"OptiCue-removed-"+Guid.NewGuid().ToString("N")+".tmp"));
        } else File.Delete(Manager);
        Registry.CurrentUser.DeleteSubKeyTree(Registration,false);
        File.Delete(State);
        // Keep the ownership marker beside retained data so reinstallation is safe.
        Log("Uninstall completed. User files kept.");
    }
    public void Launch() {
        Process.Start(new ProcessStartInfo(At("OptiCue.exe")){WorkingDirectory=root,UseShellExecute=false});
    }
}
