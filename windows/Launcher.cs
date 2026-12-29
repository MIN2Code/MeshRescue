using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;

[assembly: AssemblyTitle("Mesh Rescue")]
[assembly: AssemblyProduct("薄面拯救器")]
[assembly: AssemblyDescription("Mesh Rescue · Local thin-wall repair workbench")]
[assembly: AssemblyVersion("1.4.1.0")]
[assembly: AssemblyFileVersion("1.4.1.0")]

internal static class Launcher
{
    private static readonly string Home = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
    private static string Runtime()
    {
        string parent = Path.Combine(Home, "MeshRescue-data");
        string dir = Path.Combine(parent,"1.4.1-" + Payload.ID.Substring(0,12));
        if (File.Exists(Path.Combine(dir,"python","python.exe")) &&
            File.Exists(Path.Combine(dir,"app","server.py"))) return dir;
        Directory.CreateDirectory(parent);
        string temp=Path.Combine(parent,"extract-"+Guid.NewGuid().ToString("N"));
        Console.WriteLine("首次启动，正在解包本地运行环境…");
        Directory.CreateDirectory(temp);
        using (Stream stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("MeshRescue.zip"))
        using (ZipArchive zip=new ZipArchive(stream,ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in zip.Entries)
            {
                string target=Path.GetFullPath(Path.Combine(temp,entry.FullName));
                if (!target.StartsWith(temp+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
                    throw new IOException("压缩包中存在无效路径。");
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                using (var src=entry.Open())
                using (var dst=new FileStream(target,FileMode.CreateNew,FileAccess.Write))
                    src.CopyTo(dst);
            }
        }
        Directory.Move(temp,dir);
        return dir;
    }

    private static bool Running(string url)
    {
        var req=WebRequest.CreateHttp(url+"api/info");
        req.Proxy=null;
        req.Timeout=1400;
        req.AllowAutoRedirect=false;
        try
        {
            using(var response=req.GetResponse())
            using(var reader=new StreamReader(response.GetResponseStream()))
                return reader.ReadToEnd().Contains("mesh-rescue-v1");
        }
        catch(WebException) {return false;}
    }

    private static int Main(string[] args)
    {
        bool test=Array.IndexOf(args,"--smoke-test")>=0;
        bool hidden=test || Array.IndexOf(args,"--no-browser")>=0;
        Console.OutputEncoding=new UTF8Encoding(false);
        try
        {
            Console.Title="薄面拯救器 · Mesh Rescue 1.4.1";
            int port;
            if(!Int32.TryParse(Environment.GetEnvironmentVariable("MESH_RESCUE_PORT"),out port)
                || port<1 || port>65535) port=8773;
            string url="http://127.0.0.1:"+port+"/";
            Console.WriteLine("薄面拯救器 1.4.1   "+url);
            if(Running(url))
            {
                if (test) return 2;
                if(!hidden) Process.Start(url);
                return 0;
            }
            string dir=Runtime();
            var psi=new ProcessStartInfo(Path.Combine(dir,"python","python.exe"),
                "-B -X utf8 -u server.py"+(hidden?" --no-browser":""));
            psi.UseShellExecute=false;
            // The test runner owns its control pipe. Never pass that pipe to
            // Python, which also inspects its stdin during initialization.
            psi.RedirectStandardInput=true;
            psi.CreateNoWindow=test;
            psi.WorkingDirectory=Path.Combine(dir,"app");
            // Keep nested Bambu Studio extraction in the writable portable folder.
            string temp=Path.Combine(dir,"tmp");
            Directory.CreateDirectory(temp);
            foreach (string key in new string[] {"TMP","TEMP","TMPDIR"})
                psi.EnvironmentVariables[key]=temp;
            psi.EnvironmentVariables["OMP_NUM_THREADS"]="2";
            psi.EnvironmentVariables["MKL_THREADING_LAYER"]="SEQUENTIAL";
            psi.EnvironmentVariables["OPENBLAS_NUM_THREADS"]="1";
            psi.EnvironmentVariables["MESH_RESCUE_PORT"]=port.ToString();
            string pathFile=Path.Combine(Home,"bambu_path.txt");
            if (File.Exists(pathFile))
            {
                string exe=File.ReadAllText(pathFile).Trim().Trim('"');
                if (!Path.IsPathRooted(exe) || !File.Exists(exe) ||
                    !String.Equals(Path.GetFileName(exe),"bambu-studio.exe",StringComparison.OrdinalIgnoreCase))
                    throw new IOException("请检查 bambu_path.txt，填写 bambu-studio.exe 的完整路径。");
                psi.EnvironmentVariables["BAMBU_STUDIO_EXE"]=exe;
            }
            Console.WriteLine("请保留此窗口。处理完成后关闭窗口即可退出。");
            Console.WriteLine("任务文件夹  "+Path.Combine(dir,"app","runs"));
            using (var child=Process.Start(psi))
            {
                child.StandardInput.Close();
                if (test)
                {
                    Thread stop=new Thread(delegate() {
                        Console.ReadLine();
                        if (!child.HasExited) child.Kill();
                    });
                    stop.IsBackground=true;
                    stop.Start();
                }
                child.WaitForExit();
                if (test) return 0;
                if (child.ExitCode!=0) throw new Exception("服务启动失败，请检查端口和上方的运行日志。");
            }
            return 0;
        }
        catch(Exception e)
        {
            Console.Error.WriteLine(e.Message);
            if (!hidden && !Console.IsInputRedirected)
            {
                Console.WriteLine("请将程序放到可写的短路径中。按回车键退出。");
                Console.ReadLine();
            }
            return 1;
        }
    }
}
