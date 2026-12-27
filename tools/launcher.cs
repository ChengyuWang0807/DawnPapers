// Windows GUI 入口只启动同目录的运行环境。工作目录固定，不借助命令行解释器。
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

class Launcher {
    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try {
            string task = "open";
            string config = "";
#if INSTALL
            if (args.Length != 0) return 2;
            task = "connect";
#else
            int end = args.Length;
            if (end > 0 && args[end-1] == "--stop") {
                task = "stop";
                end--;
            }
            if (end == 2 && args[0] == "--config" && Path.IsPathRooted(args[1]) && !args[1].Contains("\"")) {
                config = " --config \"" + Path.GetFullPath(args[1]).TrimEnd('\\') + "\"";
            } else if (end != 0) return 2;
#endif
            string python = Path.Combine(root, @"runtime\pythonw.exe");
            ProcessStartInfo start = new ProcessStartInfo(python,
                    "-E -B -X utf8 -m dawn_papers.launcher " + task + config);
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            using (Process child = Process.Start(start)) {
                child.WaitForExit();
                if (child.ExitCode == 0) return 0;
                if (child.ExitCode == 3) return 3;  // 页面已说明原因
            }
        } catch (Exception) {}
        MessageBox.Show("无法启动朝闻道。请先完整解压到独立文件夹，保留程序和 runtime 目录。",
                        "朝闻道", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        return 1;
    }
}
