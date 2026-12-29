using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;

// GoldPulse OTA helper. Built with the .NET Framework csc.exe shipped with Windows.
// Usage: update_helper.exe <wait_pid> <install_dir> <stage_root> [exe_name]
static class UpdateHelper
{
    private static string _installDir = "";
    private static string _oldDir = "";
    private static string _localLog = "";
    private static string _installLog = "";
    private static string _readyFile = "";
    private static string _resultFile = "";

    private static void Log(string message)
    {
        string line = "[" + DateTime.Now.ToString("yyyy-MM-ddTHH:mm:ss", CultureInfo.InvariantCulture) + "] " + message;
        try
        {
            File.AppendAllText(_localLog, line + Environment.NewLine, new UTF8Encoding(false));
        }
        catch
        {
        }
        try
        {
            if (!string.IsNullOrEmpty(_installLog))
            {
                File.AppendAllText(_installLog, line + Environment.NewLine, new UTF8Encoding(false));
            }
        }
        catch
        {
        }
    }

    private static string JsonEscape(string value)
    {
        if (value == null)
        {
            return "";
        }
        StringBuilder builder = new StringBuilder();
        foreach (char ch in value)
        {
            switch (ch)
            {
                case '\\':
                    builder.Append("\\\\");
                    break;
                case '"':
                    builder.Append("\\\"");
                    break;
                case '\r':
                    builder.Append("\\r");
                    break;
                case '\n':
                    builder.Append("\\n");
                    break;
                case '\t':
                    builder.Append("\\t");
                    break;
                default:
                    builder.Append(ch);
                    break;
            }
        }
        return builder.ToString();
    }

    private static void WriteResult(string status, string message)
    {
        try
        {
            string time = DateTime.Now.ToString("yyyy-MM-ddTHH:mm:sszzz", CultureInfo.InvariantCulture);
            string json = "{\"status\":\"" + JsonEscape(status) + "\",\"message\":\"" + JsonEscape(message)
                + "\",\"time\":\"" + time + "\"}";
            File.WriteAllText(_resultFile, json, new UTF8Encoding(false));
        }
        catch
        {
        }
    }

    private static void MoveWithRetry(string source, string destination, int attempts)
    {
        for (int i = 0; i < attempts; i++)
        {
            try
            {
                Directory.Move(source, destination);
                return;
            }
            catch
            {
                if (i == attempts - 1)
                {
                    throw;
                }
                Thread.Sleep(250);
            }
        }
    }

    private static void CopyDirectory(string source, string destination)
    {
        Directory.CreateDirectory(destination);
        foreach (string file in Directory.GetFiles(source))
        {
            File.Copy(file, Path.Combine(destination, Path.GetFileName(file)), true);
        }
        foreach (string directory in Directory.GetDirectories(source))
        {
            CopyDirectory(directory, Path.Combine(destination, Path.GetFileName(directory)));
        }
    }

    private static void InstallStagedDirectory(string source, string destination, int attempts)
    {
        bool forceCopy = Environment.GetEnvironmentVariable("GOLDPULSE_HELPER_FORCE_COPY_FALLBACK") == "1";
        Exception last = null;
        for (int i = 0; i < attempts; i++)
        {
            try
            {
                if (Directory.Exists(destination))
                {
                    if (!RemoveWithRetry(destination, 5))
                    {
                        throw new IOException("cannot clear destination directory: " + destination);
                    }
                }
                if (!forceCopy)
                {
                    try
                    {
                        Directory.Move(source, destination);
                        return;
                    }
                    catch (IOException)
                    {
                        if (!Directory.Exists(source))
                        {
                            throw;
                        }
                        Log("directory move failed (possibly across volumes); copying staged files");
                    }
                }
                else
                {
                    Log("forced copy fallback for staged files");
                }
                CopyDirectory(source, destination);
                try
                {
                    Directory.Delete(source, true);
                }
                catch
                {
                    Log("warning: staged source cleanup failed: " + source);
                }
                return;
            }
            catch (Exception ex)
            {
                last = ex;
                if (i < attempts - 1)
                {
                    Thread.Sleep(250);
                }
            }
        }
        if (last != null)
        {
            throw last;
        }
        throw new IOException("failed to install staged directory");
    }

    private static bool RemoveWithRetry(string target, int attempts)
    {
        for (int i = 0; i < attempts; i++)
        {
            if (!Directory.Exists(target))
            {
                return true;
            }
            try
            {
                Directory.Delete(target, true);
                return true;
            }
            catch
            {
                Thread.Sleep(250);
            }
        }
        return !Directory.Exists(target);
    }

    private static bool ProcessAlive(int pid)
    {
        if (pid <= 0)
        {
            return false;
        }
        try
        {
            Process process = Process.GetProcessById(pid);
            return !process.HasExited;
        }
        catch
        {
            return false;
        }
    }

    private static void RestoreOldVersion()
    {
        try
        {
            if (string.IsNullOrEmpty(_oldDir) || !Directory.Exists(_oldDir))
            {
                return;
            }
            if (Directory.Exists(_installDir))
            {
                RemoveWithRetry(_installDir, 20);
            }
            if (!Directory.Exists(_installDir))
            {
                MoveWithRetry(_oldDir, _installDir, 40);
            }
        }
        catch
        {
        }
    }

    private static void PreserveUninstallerFiles()
    {
        if (string.IsNullOrEmpty(_oldDir) || !Directory.Exists(_oldDir))
        {
            return;
        }
        foreach (string file in Directory.GetFiles(_oldDir, "unins*.*"))
        {
            string name = Path.GetFileName(file);
            File.Copy(file, Path.Combine(_installDir, name), true);
            Log("preserved uninstaller file: " + name);
        }
    }

    private static int Main(string[] args)
    {
        try
        {
            Environment.CurrentDirectory = Path.GetTempPath();
            if (args.Length < 3)
            {
                return 2;
            }
            int waitPid = int.Parse(args[0], CultureInfo.InvariantCulture);
            _installDir = Path.GetFullPath(args[1]).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string stageRoot = Path.GetFullPath(args[2]).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string exeName = args.Length >= 4 ? args[3] : "GoldPulse.exe";
            string updatesDir = Path.GetDirectoryName(stageRoot);
            string parent = Path.GetDirectoryName(_installDir);
            _localLog = Path.Combine(updatesDir, "apply_update.log");
            _installLog = parent == null ? "" : Path.Combine(parent, "goldpulse-update.log");
            _readyFile = Path.Combine(updatesDir, "update_ready.json");
            _resultFile = Path.Combine(updatesDir, "update_result.json");
            _oldDir = _installDir + ".old-" + DateTime.Now.ToString("yyyyMMddHHmmssfff", CultureInfo.InvariantCulture);

            Log("waiting for pid " + waitPid + "; install=" + _installDir);
            DateTime deadline = DateTime.UtcNow.AddSeconds(90);
            while (ProcessAlive(waitPid) && DateTime.UtcNow < deadline)
            {
                Thread.Sleep(200);
            }
            if (ProcessAlive(waitPid))
            {
                throw new Exception("old process did not exit within 90s");
            }
            Thread.Sleep(500);
            string stageApp = Path.Combine(stageRoot, "GoldPulse");
            if (!File.Exists(Path.Combine(stageApp, exeName)))
            {
                throw new Exception("staged app is incomplete");
            }
            if (Directory.Exists(_installDir))
            {
                MoveWithRetry(_installDir, _oldDir, 40);
            }
            try
            {
                InstallStagedDirectory(stageApp, _installDir, 40);
                if (!File.Exists(Path.Combine(_installDir, exeName)))
                {
                    throw new Exception("staged app did not produce executable");
                }
                PreserveUninstallerFiles();
            }
            catch
            {
                RestoreOldVersion();
                throw;
            }
            if (File.Exists(_readyFile))
            {
                try { File.Delete(_readyFile); } catch { }
            }
            if (File.Exists(_resultFile))
            {
                try { File.Delete(_resultFile); } catch { }
            }
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = Path.Combine(_installDir, exeName);
            psi.WorkingDirectory = _installDir;
            psi.UseShellExecute = false;
            Process newProcess = Process.Start(psi);
            if (newProcess == null)
            {
                throw new Exception("failed to start new version");
            }
            Log("started new pid " + newProcess.Id.ToString(CultureInfo.InvariantCulture));
            bool ready = false;
            int readyTimeoutMs = 12000;
            string timeoutText = Environment.GetEnvironmentVariable("GOLDPULSE_READY_TIMEOUT_MS");
            int parsedTimeout;
            if (!string.IsNullOrEmpty(timeoutText) && int.TryParse(timeoutText, out parsedTimeout))
            {
                readyTimeoutMs = Math.Max(200, Math.Min(60000, parsedTimeout));
            }
            DateTime readyDeadline = DateTime.UtcNow.AddMilliseconds(readyTimeoutMs);
            while (DateTime.UtcNow < readyDeadline)
            {
                Thread.Sleep(250);
                newProcess.Refresh();
                if (newProcess.HasExited)
                {
                    break;
                }
                if (File.Exists(_readyFile))
                {
                    ready = true;
                    break;
                }
            }
            newProcess.Refresh();
            if (newProcess.HasExited)
            {
                RestoreOldVersion();
                throw new Exception("new version exited during startup; restored previous version");
            }
            if (ready)
            {
                Log("new version ready");
                bool oldRemoved = true;
                if (Directory.Exists(_oldDir))
                {
                    oldRemoved = RemoveWithRetry(_oldDir, 20);
                }
                WriteResult("ok", "update installed");
                Log("update ok; oldRemoved=" + (oldRemoved ? "True" : "False"));
            }
            else
            {
                Log("warning: ready marker not seen; new process alive; backup retained: " + _oldDir);
                WriteResult("ok", "update installed; backup retained because ready marker was not observed");
                Log("update ok; oldRemoved=False");
            }
            return 0;
        }
        catch (Exception ex)
        {
            WriteResult("failed", ex.Message);
            Log("update failed: " + ex.Message);
            RestoreOldVersion();
            return 1;
        }
    }
}
