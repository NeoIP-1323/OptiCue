using System;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("OptiCue Setup")]
[assembly: AssemblyProduct("OptiCue")]
[assembly: AssemblyCompany("OptiCue")]
[assembly: AssemblyVersion("2.2.1.0")]

internal static class Program {
    [STAThread] static int Main(string[] args) {
        // Python cache paths can exceed MAX_PATH during repair and removal.
        AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
        AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try {
            bool created;
            using(var guard=new Mutex(true, @"Local\OptiCue.Setup",out created)) {
                if (!created) { MessageBox.Show("OptiCue Setup is already open.", "OptiCue"); return 1; }
                var setup = new Setup();
#if QA
                if (args.Length==1) return Lab.Run(setup,args[0]);
#endif
                Application.Run(new SetupForm(setup));
            }
            return 0;
        } catch(Exception e) { MessageBox.Show(e.Message,"OptiCue Setup",MessageBoxButtons.OK,MessageBoxIcon.Error); return 1; }
    }
}

internal sealed class SetupForm : Form {
    readonly Setup engine;
    readonly Label title, message, note;
    readonly Button primary, secondary, cancel;
    readonly CheckBox ai;
    readonly ProgressBar progress;
    readonly Color ink=Color.FromArgb(25,37,64), muted=Color.FromArgb(68,85,113);
    Action resetHeader;
    bool busy, confirm, finished, removed;
    readonly System.Windows.Forms.Timer clock=new System.Windows.Forms.Timer{Interval=1000};
    readonly System.Diagnostics.Stopwatch elapsed=new System.Diagnostics.Stopwatch();
    readonly float scale;
    void NoteSize(int x,int y,int w,int h){note.SetBounds((int)(x*scale),(int)(y*scale),(int)(w*scale),(int)(h*scale));}
    CancellationTokenSource cancelSource;

    Label Copy(Control host,string value,int x,int y,int w,int h,float size,Color color,bool bold=false) {
        var l=new Label {Text=value,ForeColor=color,Font=new Font("Segoe UI",size,bold?FontStyle.Bold:FontStyle.Regular),
            AutoSize=false,Bounds=new Rectangle(x,y,w,h),TextAlign=ContentAlignment.MiddleLeft,UseMnemonic=false};
        host.Controls.Add(l); return l;
    }
    Button ActionButton(string text,int x,int width,bool main=false) {
        var b=new Button {Text=text,Left=x,Top=359,Size=new Size(width,40),FlatStyle=FlatStyle.Flat,
            BackColor=main?Color.FromArgb(183,59,12):Color.White,ForeColor=main?Color.White:ink,
            Font=new Font("Segoe UI",10,main?FontStyle.Bold:FontStyle.Regular),Cursor=Cursors.Hand};
        b.FlatAppearance.BorderColor=Color.FromArgb(202,211,227); b.FlatAppearance.BorderSize=main?0:1;
        Controls.Add(b);return b;
    }
    public SetupForm(Setup setup) {
        engine=setup;
        AutoScaleMode=AutoScaleMode.None;
        using(var graphics=CreateGraphics())scale=graphics.DpiX/96f;
        FormBorderStyle=FormBorderStyle.FixedSingle; MaximizeBox=false; StartPosition=FormStartPosition.CenterScreen;
        Text="OptiCue Setup"; Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        ClientSize=new Size(600,424); BackColor=Color.White;
        var header=new Panel {BackColor=Color.FromArgb(26,34,57),Width=600,Height=72};
        Controls.Add(header);
        header.Controls.Add(new PictureBox {Image=Icon.ToBitmap(),Bounds=new Rectangle(28,16,40,40),SizeMode=PictureBoxSizeMode.Zoom});
        Copy(header,"OptiCue",80,9,265,51,17,Color.White,true);
        var tag=Copy(header,"Windows  ·  2.2.1",339,12,229,46,10,Color.FromArgb(210,219,239));
        tag.TextAlign=ContentAlignment.MiddleRight;
        title=Copy(this,"",27,87,552,45,16,ink,true);
        message=Copy(this,"",29,134,543,64,10.5f,muted);
        var card=new Panel {Bounds=new Rectangle(30,213,540,108),BackColor=Color.FromArgb(241,245,251)};
        Controls.Add(card);
        ai=new CheckBox {Text="Install local AI for transcription and translation",Bounds=new Rectangle(16,9,514,32),
            Checked=true,AutoSize=false,Font=new Font("Segoe UI",10.5f,FontStyle.Bold),ForeColor=ink};
        card.Controls.Add(ai);
        progress=new ProgressBar {Bounds=new Rectangle(18,19,504,12),Visible=false,Style=ProgressBarStyle.Continuous};
        card.Controls.Add(progress);
        note=Copy(card,"",14,42,508,57,9.75f,muted);
        Controls.Add(new Panel{Bounds=new Rectangle(0,337,600,1),BackColor=Color.FromArgb(221,227,238)});
        cancel=ActionButton("Cancel",30,99);
        secondary=ActionButton("Repair",298,118);
        primary=ActionButton("Install",428,142,true);
        secondary.Click+=delegate {
            if(finished) {
                try { engine.ShowNotices(); }
                catch(Exception e) { MessageBox.Show(this,e.Message,Text); }
            } else if(confirm) Welcome();
            else Run(false);
        };
        primary.Click+=delegate {
            if(finished) {
                if(!removed) { try {engine.Launch();} catch(Exception e){ MessageBox.Show(this,e.Message,Text);return;} }
                Close();return;
            }
            if(confirm) { Run(true);return; }
            if(engine.Exists) {
                confirm=true;
                title.Text="Uninstall OptiCue?";
                message.Text="This removes the app, its private Python environments and its shortcuts from your account.";
                ai.Visible=false; NoteSize(14,5,507,95);
                note.Text="Your subtitle files, jobs and settings will stay on this PC. Shared models and tools installed separately will also stay.";
                secondary.Text="Go back"; primary.Text="Uninstall"; AcceptButton=secondary;secondary.Focus();
            } else Run(false);
        };
        cancel.Click+=delegate { if(busy) RequestStop();else Close(); };
        ai.CheckedChanged+=delegate { Explain(); };
        FormClosing+=delegate(object sender,FormClosingEventArgs e) {if(busy){ e.Cancel=true; RequestStop(); }};
        clock.Tick+=delegate {
            tag.Text=String.Format("{0}%   ·   {1}:{2:00}",progress.Value,(int)elapsed.Elapsed.TotalMinutes,elapsed.Elapsed.Seconds);
        };
        FormClosed+=delegate {clock.Dispose();};
        resetHeader=delegate {tag.Text="Windows  ·  2.2.1";};
        Scale(new SizeF(scale,scale));
        CancelButton=cancel; Welcome();
    }
    void Explain() {
        note.Text=ai.Checked ?
            "Downloads Cohere Transcribe, Ollama and Gemma 4 as needed. Allow 30 GB of free space for a fresh setup." :
            "Use embedded text tracks and convert Chinese scripts. Allow 2 GB free. Run setup again to add local AI.";
    }
    void Welcome() {
        finished=confirm=false;
        bool installed=engine.Exists;
        title.Text=installed?"OptiCue is already installed":engine.Started?"Continue installing OptiCue":"Install OptiCue";
        message.Text=installed?"Uninstall OptiCue or repair the existing installation. Choose Repair to add local AI without losing your projects." :
            "Setup downloads Python and the media tools it needs, then adds OptiCue to your desktop and Start menu. Keep this PC online.";
        ai.Visible=true; ai.Checked=!installed || engine.IncludesAI;
        ai.Enabled=!installed || !engine.IncludesAI;
        NoteSize(14,42,508,57); Explain();
        secondary.Text="Repair"; secondary.Visible=installed;
        primary.Text=installed?"Uninstall":engine.Started?"Retry":"Install";
        cancel.Text="Cancel"; cancel.Visible=true; cancel.Enabled=true;
        AcceptButton=installed?null:primary;
    }
    void RequestStop() {
        if(cancel.Enabled && cancelSource!=null) {
            cancel.Enabled=false; cancel.Text="Stopping";cancelSource.Cancel();
        }
    }
    void Display(int percent,string stage,string details) {
        if(IsDisposed) return;
        if(InvokeRequired){ BeginInvoke(new Action<int,string,string>(Display),percent,stage,details); return; }
        progress.Value=Math.Min(100,Math.Max(0,percent)); message.Text=stage;
        note.Text=details; if(percent>=96) cancel.Enabled=false;
    }
    async void Run(bool uninstall) {
        if(busy) return;
        bool includeAI=ai.Checked;
        busy=true; elapsed.Restart();clock.Start();cancelSource=new CancellationTokenSource(); var token=cancelSource.Token;
        ai.Visible=false;secondary.Visible=false;primary.Visible=false;progress.Visible=true;
        cancel.Enabled=!uninstall; NoteSize(14,36,512,64);
        title.Text=uninstall?"Uninstalling OptiCue":engine.Exists?"Repairing OptiCue":"Installing OptiCue";
        engine.Progress=Display;
        try {
            await Task.Run(delegate { if(uninstall) engine.Uninstall(); else engine.Install(includeAI,token); });
            removed=uninstall;finished=true;
            title.Text=removed?"OptiCue has been uninstalled":"OptiCue is ready";
            message.Text=removed?"Your projects, settings and shared model downloads were kept.":
                "You can now open OptiCue from the desktop or Start menu.";
            progress.Value=100;
            note.Text=removed?"You can install OptiCue again at any time.":includeAI?
                "Drop a video into the app, select your languages and choose Generate subtitles.":
                "Choose an embedded text track. Turn off online research and AI review for model-free export.";
            secondary.Text="Notices"; secondary.Visible=!removed;
            primary.Text=removed?"Close":"Open OptiCue"; cancel.Visible=!removed;cancel.Text="Close";
            AcceptButton=primary;
        } catch(Exception e) {
            clock.Stop();resetHeader();progress.Visible=false;Welcome();ai.Checked=includeAI;
            title.Text=token.IsCancellationRequested?"Setup paused":uninstall?"Removal could not finish":"Setup needs attention";
            message.Text=token.IsCancellationRequested?"Run setup again to continue. Existing projects have been kept.":e.GetBaseException().Message;
            if(!token.IsCancellationRequested) {
                note.Text="Check your connection and available disk space, then try again. Setup details are in the OptiCue setup log.";
                if(File.Exists(engine.LogPath)) {
                    var trouble=MessageBox.Show(this,message.Text+"\n\nOpen the local setup log?","OptiCue Setup",MessageBoxButtons.YesNo,MessageBoxIcon.Warning);
                    if(trouble==DialogResult.Yes) System.Diagnostics.Process.Start("notepad.exe","\""+engine.LogPath+"\"");
                }
            }
        } finally {
            clock.Stop();resetHeader();busy=false;cancelSource.Dispose();cancelSource=null;primary.Visible=true;cancel.Enabled=true;
        }
    }
}
