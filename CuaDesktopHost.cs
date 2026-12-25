// Single-use standard desktop companion for an attended WBSM share.
// Accepts one PID, never a path, command line, script, endpoint or credential.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

internal static class CuaDesktopHost
{
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out int pid);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process, out uint exit);
    [DllImport("kernel32.dll")] static extern bool ProcessIdToSessionId(int pid, out int session);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder text, ref int size);
    [DllImport("advapi32.dll")] static extern bool OpenProcessToken(IntPtr process, int access, out IntPtr token);
    [DllImport("advapi32.dll")] static extern bool GetTokenInformation(IntPtr token, int kind, IntPtr data, int size, out int used);
    [DllImport("user32.dll")] static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern IntPtr GetThreadDesktop(uint thread);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern bool GetUserObjectInformation(IntPtr obj, int type, StringBuilder name, int size, out int used);
    [DllImport("wtsapi32.dll")]
    static extern bool WTSQuerySessionInformation(IntPtr server, int session, int kind, out IntPtr data, out int size);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr data);

    static bool NormalDesktop(IntPtr desktop)
    {
        int size;
        var name = new StringBuilder(128);
        return desktop != IntPtr.Zero && GetUserObjectInformation(desktop, 2, name, name.Capacity * 2, out size)
            && name.ToString() == "Default";
    }

    static bool Active()
    {
        IntPtr state;
        int size;
        if (!WTSQuerySessionInformation(IntPtr.Zero, -1, 8, out state, out size)) return false;
        try { if (size != 4 || Marshal.ReadInt32(state) != 0) return false; }
        finally { WTSFreeMemory(state); }
        IntPtr desk = OpenInputDesktop(0, false, 1);
        if (desk == IntPtr.Zero) return false;
        try { return NormalDesktop(desk) && NormalDesktop(GetThreadDesktop(GetCurrentThreadId())); }
        finally { CloseDesktop(desk); }
    }

    static int Number(IntPtr token, int kind)
    {
        var value = Marshal.AllocHGlobal(4);
        try {
            int used;
            if (!GetTokenInformation(token, kind, value, 4, out used) || used != 4)
                throw new UnauthorizedAccessException();
            return Marshal.ReadInt32(value);
        } finally { Marshal.FreeHGlobal(value); }
    }

    // Compare the interactive user and session on both ends. The UI must be
    // elevated, but this helper, the selected application and Cua must not be.
    static bool Identity(IntPtr handle, int pid, bool owner)
    {
        int session;
        IntPtr token;
        using (var self = Process.GetCurrentProcess()) {
            if (!ProcessIdToSessionId(pid, out session) || self.SessionId != session || session == 0)
                return false;
        }
        if (!OpenProcessToken(handle, 8, out token)) return false;
        try {
            int size;
            var info = Marshal.AllocHGlobal(512);
            try {
                if (Number(token, 8) != 1 || !GetTokenInformation(token, 1, info, 512, out size))
                    return false;
                using (var self = WindowsIdentity.GetCurrent()) {
                    if (!new SecurityIdentifier(Marshal.ReadIntPtr(info)).Equals(self.User)) return false;
                }
                if (owner) return Number(token, 20) != 0;
                return Number(token, 20) == 0 && Number(token, 26) == 0 &&
                    GetTokenInformation(token, 25, info, 512, out size) &&
                    new SecurityIdentifier(Marshal.ReadIntPtr(info)).Value == "S-1-16-8192";
            } finally { Marshal.FreeHGlobal(info); }
        } finally { CloseHandle(token); }
    }

    static string Digest(Stream file)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
    }

    static bool Parent(IntPtr handle, int pid, string expected, bool sample)
    {
        var name = new StringBuilder(32768);
        int count = name.Capacity;
        if (!Identity(handle, pid, true) && !(sample && Identity(handle, pid, false))) return false;
        if (!QueryFullProcessImageName(handle, 0, name, ref count)) return false;
        using (var source = File.OpenRead(name.ToString())) return Digest(source) == expected;
    }

    static bool Running(IntPtr process)
    {
        uint code;
        return GetExitCodeProcess(process, out code) && code == 259;
    }

    static NamedPipeClientStream Connect(string name, int parent)
    {
        var pipe = new NamedPipeClientStream(".", name, PipeDirection.InOut, PipeOptions.None,
                                             TokenImpersonationLevel.Anonymous);
        try {
            pipe.Connect(3000);
            int server;
            if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out server) || server != parent)
                throw new UnauthorizedAccessException();
            return pipe;
        } catch { pipe.Dispose(); throw; }
    }

    static bool Plain(string path)
    {
        return (File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0;
    }

    // Redirected process stdin is a buffered FileStream on .NET Framework.
    // A short JSON-RPC initialize request must reach Cua before it can reply.
    static Task Relay(Stream source, Stream destination)
    {
        return Task.Factory.StartNew(delegate {
            var bytes = new byte[65536];
            int count;
            while ((count = source.Read(bytes, 0, bytes.Length)) != 0) {
                destination.Write(bytes, 0, count);
                destination.Flush();
            }
        }, TaskCreationOptions.LongRunning);
    }

    static int RunDriver(int pid, IntPtr parent, EventWaitHandle stop,
                         NamedPipeClientStream input, NamedPipeClientStream output)
    {
        var directory = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
        if (!directory.Name.StartsWith("wbsm-cua-", StringComparison.Ordinal) || directory.Parent == null)
            return 31;
        string root = directory.Parent.FullName;
        string folder = Path.Combine(root, "managed");
        string driver = Path.Combine(folder, "cua-driver.exe");
        string uia = Path.Combine(folder, "cua-driver-uia.exe");
        if (!Plain(root) || !Plain(directory.FullName) || !Plain(folder) || !Plain(driver) || !Plain(uia)) return 32;
        if (pid == 0) using (var self = Process.GetCurrentProcess()) pid = self.Id;
        var target = OpenProcess(0x1000, false, pid);
        if (target == IntPtr.Zero) return 33;
        try {
            // Keep both verified files open read-only until the driver exits.
            using (var exe = File.OpenRead(driver))
            using (var companion = File.OpenRead(uia)) {
                if (Array.IndexOf(CuaPins.Pairs, Digest(exe) + Digest(companion)) < 0) return 34;
                if (!Identity(target, pid, false) || !Running(target) || !Running(parent)
                    || !Active() || stop.WaitOne(0)) return 35;
                var start = new ProcessStartInfo(driver, "mcp --pid " + pid.ToString(System.Globalization.CultureInfo.InvariantCulture)) {
                    UseShellExecute = false, WorkingDirectory = folder, CreateNoWindow = true,
                    RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
                };
                start.EnvironmentVariables["DO_NOT_TRACK"] = "1";
                using (var child = Process.Start(start)) {
                    try {
                        if (!Identity(child.Handle, child.Id, false)) return 36;
                        Task stdin = Relay(input, child.StandardInput.BaseStream);
                        Task stdout = Relay(child.StandardOutput.BaseStream, output);
                        Task stderr = Relay(child.StandardError.BaseStream, Stream.Null);
                        while (!stop.WaitOne(150)) {
                            if (!Running(parent) || !Running(target) || !Active()) break;
                            if (child.HasExited) {
                                // Let an already buffered final MCP response reach the UI.
                                if (!stdout.IsCompleted) Task.WaitAny(new Task[] { stdout }, 500);
                                return child.ExitCode;
                            }
                            if (stdout.IsCompleted || stdin.IsCompleted || stderr.IsFaulted) {
                                // EOF can precede process signalling. Preserve the actual
                                // status instead of converting an early driver exit to 0.
                                if (child.WaitForExit(200)) return child.ExitCode;
                                return stdout.IsFaulted ? 51 : stdin.IsFaulted ? 52 :
                                    stderr.IsFaulted ? 53 : 54;
                            }
                        }
                    } finally {
                        if (!child.HasExited) {
                            child.Kill();
                            child.WaitForExit(3000);
                        }
                    }
                }
            }
        } finally { CloseHandle(target); }
        return 0;
    }

    // A separate, non-interactive test surface. It never starts a driver or
    // accepts a command, path, text or target PID from the remote client.
    sealed class Sample : System.Windows.Forms.Form
    {
        protected override bool ShowWithoutActivation { get { return true; } }

        public static int Display(IntPtr parent, EventWaitHandle stop, NamedPipeClientStream ready)
        {
            using (var form = new Sample())
            using (var tick = new System.Windows.Forms.Timer())
            using (var heading = new System.Drawing.Font("Segoe UI", 18, System.Drawing.FontStyle.Bold))
            using (var body = new System.Drawing.Font("Segoe UI", 12)) {
                form.Text = "WBSM Cua  |  Read-only test";
                form.FormBorderStyle = System.Windows.Forms.FormBorderStyle.FixedDialog;
                form.MaximizeBox = form.MinimizeBox = false;
                form.StartPosition = System.Windows.Forms.FormStartPosition.CenterScreen;
                form.BackColor = System.Drawing.Color.White;
                form.Font = body;
                form.ClientSize = new System.Drawing.Size(506, 204);
                var title = new System.Windows.Forms.Label { AutoSize = true, Left = 22, Top = 18, Font = heading,
                    ForeColor = System.Drawing.Color.FromArgb(15, 93, 150), Text = "WBSM  /  Cua capture test" };
                var host = new System.Windows.Forms.Label { AutoSize = true, Left = 24, Top = 72,
                    Text = Environment.MachineName + "    |    WBSM v" + CuaPins.Version };
                var clock = new System.Windows.Forms.Label { AutoSize = true, Left = 24, Top = 108 };
                var note = new System.Windows.Forms.Label { AutoSize = true, Left = 24, Top = 156,
                    Text = "Read only    /    Close this window to end the test" };
                form.Controls.AddRange(new System.Windows.Forms.Control[] { title, host, clock, note });
                Action update = delegate {
                    if (stop.WaitOne(0) || !Running(parent) || !Active()) { form.Close(); return; }
                    clock.Text = DateTimeOffset.Now.ToString("yyyy-MM-dd  HH:mm:ss  zzz",
                        System.Globalization.CultureInfo.InvariantCulture);
                };
                form.Shown += delegate {
                    update();
                    if (form.IsDisposed || !form.Visible) return;
                    form.Refresh();
                    ready.WriteByte(1);
                    ready.Flush();
                };
                tick.Interval = 500;
                tick.Tick += delegate { update(); };
                tick.Start();
                System.Windows.Forms.Application.Run(form);
            }
            return 0;
        }
    }

    [STAThread]
    static int Main(string[] args)
    {
        int pid;
        bool sample = args.Length == 4 && args[3] == "sample";
        if ((!sample && args.Length != 3) || !Int32.TryParse(args[0], out pid) || pid <= 0 ||
            !Regex.IsMatch(args[1], @"\A[0-9a-f]{32}\z") || !Regex.IsMatch(args[2], @"\A[0-9a-f]{64}\z")) return 2;
        string name = "wbsm-desktop-worker-" + args[1];
        try {
            bool fresh;
            using (var cancel = new EventWaitHandle(false, EventResetMode.ManualReset, @"Local\" + name, out fresh)) {
                if (!fresh) return 11;
                using (var input = Connect(name, pid))
                using (var output = sample ? null : Connect(name + "-out", pid))
                using (var self = Process.GetCurrentProcess()) {
                    if (!Active() || !Identity(self.Handle, self.Id, false)) return 12;
                    var parent = OpenProcess(0x1000, false, pid);
                    if (parent == IntPtr.Zero) return 13;
                    try {
                        if (!Parent(parent, pid, args[2], sample)) return 14;
                        if (sample) return Sample.Display(parent, cancel, input);
                        // The elevated UI validates both pipe clients before sending one target PID.
                        var request = new BinaryReader(input).ReadInt32AsyncBounded();
                        if (request < 0 || cancel.WaitOne(0)) return 15;
                        return RunDriver(request, parent, cancel, input, output);
                    } finally { CloseHandle(parent); }
                }
            }
        } catch (UnauthorizedAccessException) { return 41; }
          catch (IOException) { return 42; }
          catch (System.ComponentModel.Win32Exception) { return 43; }
          catch (Exception) { return 44; }
    }

    static int ReadInt32AsyncBounded(this BinaryReader reader)
    {
        Task<int> pending = Task.Run(() => reader.ReadInt32());
        return pending.Wait(15000) ? pending.Result : -1;
    }
}
