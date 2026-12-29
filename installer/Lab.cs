// Compiled only into the test harness. No registration or real desktop shortcuts.
using System;
using System.IO;
using System.Threading;
using System.Drawing;
using System.Windows.Forms;
internal static class Lab {
    internal static readonly string DirectoryPath=GetPath();
    static string GetPath(){
        var folder=AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        if(folder.EndsWith(@"\Lab profile\OptiCue",StringComparison.OrdinalIgnoreCase)) return folder;
        return Path.Combine(folder,"Lab profile","OptiCue");
    }
    internal static int Run(Setup setup,string mode) {
        try {
            Directory.CreateDirectory(Path.GetDirectoryName(DirectoryPath));
            setup.Progress=delegate(int n,string s,string detail){Console.WriteLine("{0} {1}: {2}",n,s,detail);};
            if(mode.StartsWith("capture")){
                using(var f=new SetupForm(setup)) {
                    f.StartPosition=FormStartPosition.Manual; f.Location=new Point(-5000,-5000);
                    f.Show(); Application.DoEvents();
                    if(mode=="capture-confirm") {
                        if(!setup.Exists)throw new InvalidOperationException();
                        foreach(Control c in f.Controls)
                            if(c is Button && c.Text=="Uninstall"){((Button)c).PerformClick();break;}
                        Application.DoEvents();
                    }
                    using(var bmp=new Bitmap(f.Width,f.Height)){
                        f.DrawToBitmap(bmp,new Rectangle(0,0,f.Width,f.Height));
                        bmp.Save(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,mode+".png"));
                    }
                    f.Close();
                }
            } else if(mode=="install"||mode=="ai")setup.Install(mode=="ai",CancellationToken.None);
            else if(mode=="uninstall")setup.Uninstall();
            else if(mode!="status")return 2;
            Console.WriteLine("Installed={0} AI={1}",setup.Exists,setup.IncludesAI);return 0;
        }catch(Exception ex){Console.Error.WriteLine(ex);return 1;}
    }
}
