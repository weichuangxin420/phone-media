// WpdBridge.cs - fixed-path launcher that runs wpd-helper.exe as SYSTEM.
//
// WHY THIS EXISTS
//   Reading media over WPD needs a SYSTEM context (see WpdHelper.cs), and the
//   app is an ordinary user process. The first version of that hop staged a
//   freshly written .cmd in the user-writable TEMP and had a scheduled task
//   execute it - which meant that anyone able to write to TEMP could get
//   arbitrary code running as SYSTEM. That is the "must fix before delivery"
//   item in docs/windows-wpd-channel.md.
//
//   This binary replaces it. The scheduled task now points at one fixed,
//   app-owned executable that takes no arguments from the caller. It reads a
//   request file from the app's bridge directory, and the only thing that file
//   can ask for is a wpd-helper.exe command line. Nothing on the SYSTEM side
//   is user-authored any more: the worst a hostile request file can do is run
//   the helper with chosen arguments, which is bounded by the helper's own CLI
//   and by the destination checks below.
//
//   Residual risk, stated plainly: the task still points into the install
//   directory, so if that directory is writable by a non-administrator, such a
//   user can replace this executable. That is a weaker position than the TEMP
//   scheme (which needed no write access to the install at all) but it is not
//   zero. Registering from an admin-only location would close it; that was
//   considered and declined.
//
// PROTOCOL
//   wpd-bridge.exe --request <path>
//
//   Request file, UTF-8, one item per line:
//     line 1     token, [A-Za-z0-9]{1,64} - names the response files
//     line 2..N  the wpd-helper.exe argument vector, one argument per line,
//                argv[0] (the program name) first, exactly as the caller would
//                pass it to CreateProcess
//
//   Responses, written next to the request file:
//     out-<token>.json   helper stdout (UTF-8, no BOM)
//     err-<token>.txt    helper stderr
//     code-<token>.txt   exit code, written LAST so its appearance is a
//                        reliable completion signal
//
//   The request file is deleted as soon as it has been read.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;

internal static class WpdBridge
{
    const int TIMEOUT_MS = 300000;

    const int EXIT_OK = 0;
    const int EXIT_USAGE = 64;
    const int EXIT_BAD_REQUEST = 65;
    const int EXIT_FORBIDDEN_TARGET = 66;
    const int EXIT_TIMEOUT = 67;
    const int EXIT_INTERNAL = 70;

    static int Main(string[] args)
    {
        string requestPath = null;
        for (int i = 0; i + 1 < args.Length; i++)
        {
            if (args[i] == "--request") requestPath = args[i + 1];
        }
        if (string.IsNullOrEmpty(requestPath))
        {
            Console.Error.WriteLine("usage: wpd-bridge.exe --request PATH");
            return EXIT_USAGE;
        }

        string directory;
        try { directory = Path.GetDirectoryName(Path.GetFullPath(requestPath)); }
        catch (Exception ex) { Console.Error.WriteLine("bad request path: " + ex.Message); return EXIT_USAGE; }

        string token;
        List<string> argv;
        try
        {
            ReadRequest(requestPath, out token, out argv);
        }
        catch (Exception ex)
        {
            // No token, so there is nowhere to put a response the caller will
            // be looking for. stderr is the only channel left.
            Console.Error.WriteLine("request_error: " + ex.Message);
            return EXIT_BAD_REQUEST;
        }

        string stdoutPath = Path.Combine(directory, "out-" + token + ".json");
        string stderrPath = Path.Combine(directory, "err-" + token + ".txt");
        string codePath = Path.Combine(directory, "code-" + token + ".txt");

        string violation;
        if (FindViolation(argv, out violation))
        {
            WriteFailure(stdoutPath, stderrPath, codePath,
                         "forbidden_target", violation, EXIT_FORBIDDEN_TARGET);
            return EXIT_FORBIDDEN_TARGET;
        }

        // argv[0] is the program name, following the usual exec convention. The
        // bridge decides which program actually runs, so this only checks that
        // the caller is asking for the helper it is supposed to ask for - a
        // request cannot redirect the bridge at some other executable.
        if (!string.Equals(Path.GetFileName(argv[0]), "wpd-helper.exe",
                           StringComparison.OrdinalIgnoreCase))
        {
            WriteFailure(stdoutPath, stderrPath, codePath, "forbidden_target",
                         "request must name wpd-helper.exe, got: " + argv[0],
                         EXIT_FORBIDDEN_TARGET);
            return EXIT_FORBIDDEN_TARGET;
        }
        List<string> helperArguments = argv.GetRange(1, argv.Count - 1);

        string helper = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "wpd-helper.exe");
        if (!File.Exists(helper))
        {
            WriteFailure(stdoutPath, stderrPath, codePath,
                         "helper_missing", "wpd-helper.exe not found next to wpd-bridge.exe",
                         EXIT_INTERNAL);
            return EXIT_INTERNAL;
        }

        ProcessStartInfo start = new ProcessStartInfo(helper);
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardOutput = true;
        start.RedirectStandardError = true;
        start.StandardOutputEncoding = new UTF8Encoding(false);
        start.StandardErrorEncoding = new UTF8Encoding(false);
        start.Arguments = QuoteArguments(helperArguments);

        StringBuilder outText = new StringBuilder();
        StringBuilder errText = new StringBuilder();

        try
        {
            using (Process process = new Process())
            {
                process.StartInfo = start;
                process.OutputDataReceived += delegate (object s, DataReceivedEventArgs e)
                {
                    if (e.Data != null) outText.Append(e.Data).Append('\n');
                };
                process.ErrorDataReceived += delegate (object s, DataReceivedEventArgs e)
                {
                    if (e.Data != null) errText.Append(e.Data).Append('\n');
                };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(TIMEOUT_MS))
                {
                    try { process.Kill(); } catch { }
                    WriteFailure(stdoutPath, stderrPath, codePath,
                                 "timeout", "wpd-helper.exe did not finish within "
                                 + (TIMEOUT_MS / 1000) + "s", EXIT_TIMEOUT);
                    return EXIT_TIMEOUT;
                }
                // Second call: flushes whatever the async readers still hold.
                process.WaitForExit();
                WriteText(stdoutPath, outText.ToString());
                WriteText(stderrPath, errText.ToString());
                File.WriteAllText(codePath, process.ExitCode.ToString(CultureInfo.InvariantCulture) + Environment.NewLine);
            }
        }
        catch (Exception ex)
        {
            WriteFailure(stdoutPath, stderrPath, codePath, "internal_error", ex.Message, EXIT_INTERNAL);
            return EXIT_INTERNAL;
        }
        return EXIT_OK;
    }

    static void ReadRequest(string path, out string token, out List<string> argv)
    {
        string[] lines = File.ReadAllLines(path, new UTF8Encoding(false));
        // Consume the request immediately: a stale file must not be replayable.
        try { File.Delete(path); } catch { }

        if (lines.Length < 2) throw new InvalidDataException("request needs a token line and at least one argument");

        token = lines[0].Trim();
        if (!Regex.IsMatch(token, "^[A-Za-z0-9]{1,64}$"))
            throw new InvalidDataException("token must be 1-64 alphanumeric characters");

        argv = new List<string>();
        for (int i = 1; i < lines.Length; i++)
        {
            string argument = lines[i];
            if (argument.Length == 0) continue;
            foreach (char c in argument)
            {
                if (char.IsControl(c))
                    throw new InvalidDataException("argument contains a control character");
            }
            argv.Add(argument);
        }
        // argv[0] is the program name and at least one real argument must follow.
        if (argv.Count < 2) throw new InvalidDataException("argument vector needs a program name and a command");
    }

    /// <summary>Arguments of the form "--out PATH" / "--thumb-dir PATH" make
    /// the helper (running as SYSTEM) create a file. Writing media bytes into
    /// the Windows or Program Files trees as SYSTEM is the one outcome worth
    /// blocking outright, so those prefixes are refused. Everything else stays
    /// allowed, because the user picks the export folder and it can be
    /// anywhere they like.</summary>
    static bool FindViolation(List<string> argv, out string violation)
    {
        violation = null;
        for (int i = 0; i + 1 < argv.Count; i++)
        {
            string flag = argv[i];
            if (flag != "--out" && flag != "--thumb-dir") continue;

            string target;
            try { target = Path.GetFullPath(argv[i + 1]); }
            catch (Exception ex) { violation = "cannot resolve " + flag + " path: " + ex.Message; return true; }

            if (IsForbidden(target))
            {
                violation = flag + " points at a protected location: " + target;
                return true;
            }
        }
        return false;
    }

    static bool IsForbidden(string fullPath)
    {
        // A bare drive root, e.g. "D:\", is never a legitimate media target.
        if (Path.GetPathRoot(fullPath).Length == fullPath.Length) return true;

        string[] roots =
        {
            Environment.GetFolderPath(Environment.SpecialFolder.Windows),
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            Environment.GetFolderPath(Environment.SpecialFolder.System),
        };
        foreach (string root in roots)
        {
            if (string.IsNullOrEmpty(root)) continue;
            string prefix = root.TrimEnd('\\') + "\\";
            if (fullPath.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return true;
        }
        return false;
    }

    /// <summary>MSVCRT argument quoting, so that paths with spaces and quotes
    /// survive the hop into the helper exactly as Python built them.</summary>
    static string QuoteArguments(List<string> argv)
    {
        StringBuilder builder = new StringBuilder();
        for (int i = 0; i < argv.Count; i++)
        {
            if (i > 0) builder.Append(' ');
            AppendArgument(builder, argv[i]);
        }
        return builder.ToString();
    }

    static void AppendArgument(StringBuilder builder, string argument)
    {
        if (argument.Length > 0 && argument.IndexOfAny(new[] { ' ', '\t', '"' }) < 0)
        {
            builder.Append(argument);
            return;
        }
        builder.Append('"');
        for (int i = 0; i < argument.Length; i++)
        {
            int backslashes = 0;
            while (i < argument.Length && argument[i] == '\\') { backslashes++; i++; }
            if (i == argument.Length)
            {
                builder.Append('\\', backslashes * 2);
                break;
            }
            if (argument[i] == '"')
            {
                builder.Append('\\', backslashes * 2 + 1);
                builder.Append('"');
            }
            else
            {
                builder.Append('\\', backslashes);
                builder.Append(argument[i]);
            }
        }
        builder.Append('"');
    }

    static void WriteFailure(string stdoutPath, string stderrPath, string codePath,
                             string code, string message, int exitCode)
    {
        JsonWriter json = new JsonWriter();
        json.Obj().Field("ok", false).Field("code", code).Field("error", message).End();
        WriteText(stdoutPath, json.ToString() + "\n");
        WriteText(stderrPath, message + "\n");
        WriteText(codePath, exitCode.ToString(CultureInfo.InvariantCulture) + Environment.NewLine);
    }

    static void WriteText(string path, string text)
    {
        File.WriteAllText(path, text, new UTF8Encoding(false));
    }
}

/// <summary>Minimal JSON writer. Kept local so wpd-bridge.exe compiles without
/// referencing anything the helper needs.</summary>
internal sealed class JsonWriter
{
    readonly StringBuilder _builder = new StringBuilder();
    bool _first = true;
    bool _isObject;

    public JsonWriter Obj()
    {
        _builder.Append('{');
        _first = true;
        _isObject = true;
        return this;
    }

    public JsonWriter Field(string name, string value)
    {
        Separator();
        AppendString(name);
        _builder.Append(':');
        if (value == null) _builder.Append("null");
        else AppendString(value);
        return this;
    }

    public JsonWriter Field(string name, bool value)
    {
        Separator();
        AppendString(name);
        _builder.Append(':').Append(value ? "true" : "false");
        return this;
    }

    public JsonWriter End()
    {
        _builder.Append('}');
        return this;
    }

    void Separator()
    {
        if (!_isObject) throw new InvalidOperationException("no object open");
        if (!_first) _builder.Append(',');
        _first = false;
    }

    void AppendString(string value)
    {
        _builder.Append('"');
        foreach (char c in value)
        {
            switch (c)
            {
                case '"': _builder.Append("\\\""); break;
                case '\\': _builder.Append("\\\\"); break;
                case '\n': _builder.Append("\\n"); break;
                case '\r': _builder.Append("\\r"); break;
                case '\t': _builder.Append("\\t"); break;
                default:
                    if (c < ' ') _builder.Append("\\u").Append(((int)c).ToString("x4"));
                    else _builder.Append(c);
                    break;
            }
        }
        _builder.Append('"');
    }

    public override string ToString() { return _builder.ToString(); }
}
