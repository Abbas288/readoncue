using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Management;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using Microsoft.Win32.SafeHandles;

internal static class TerminalBridge
{
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    private static readonly int[] Colors = { 24, 29, 54, 94, 88, 30 };
    private static readonly Regex Markers = new Regex("\u2063[\u200b\u200c]{48}\u2063", RegexOptions.Compiled);

    internal sealed class TabBinding
    {
        public string Element { get; set; }
        public int Color { get; set; }
        public uint ClientId { get; set; }
        public long CreatedAt { get; set; }
    }

    private sealed class ProcessEntry
    {
        public uint Pid, ParentId;
        public string Exe;
    }

    private sealed class ClaudeProcess
    {
        public bool IsClaude, Interactive;
        public uint Pid;
        public string Slot, Terminal, Program;
        public long CreatedAt;
    }

    private sealed class Tab
    {
        public string Terminal, Element, Name;
        public string[] PaneTitles;
    }

    private sealed class LiveTab
    {
        public int Color;
        public bool ColorApplied;
        public DateTime LastMarkerTime;
        public string Fallback;
    }

    [MTAThread]
    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        uint pid;
        if (args.Length < 2 || !uint.TryParse(args[1], out pid) || pid == 0) return 2;
        try
        {
            if ((args.Length == 2 || args.Length == 3) && args[0] == "--identify")
            {
                var probes = new Dictionary<uint, ClaudeProcess>();
                var processes = GetProcesses();
                var saved = args.Length == 3 ? LoadBindings(args[2]) : new Dictionary<string, TabBinding>();
                foreach (var entry in Ancestors(pid, processes))
                {
                    if (!IsClaudeOrNode(entry)) continue;
                    var slot = TerminalSlot(entry.Pid, processes);
                    TabBinding k;
                    if (slot != null && saved.TryGetValue(slot, out k) && k.ClientId == entry.Pid && k.CreatedAt == CreatedAt(entry.Pid))
                    {
                        Console.WriteLine(slot);
                        return 0;
                    }
                    var app = InspectProcess(entry, processes, probes);
                    if (!app.IsClaude) continue;
                    if (app.Interactive) Console.WriteLine(app.Slot);
                    break;
                }
                return 0;
            }
            string testProgram = null;
#if TEST
            if (args.Length == 4) testProgram = args[3];
#endif
            if ((args.Length != 3 && testProgram == null) || args[0] != "--watch") return 2;
            var result = Console.Out;
            FreeConsole();
            Console.SetOut(result);
            using (var owner = Process.GetProcessById((int)pid))
                Watch(owner, args[2], testProgram);
            return 0;
        }
        catch (Exception ex)
        {
            if (!(ex is IOException || ex is ArgumentException || ex is InvalidOperationException)) throw;
            return 1;
        }
    }

    private static void Watch(Process owner, string bindingsPath, string testProgram)
    {
        var bindings = LoadBindings(bindingsPath);
        var probes = new Dictionary<uint, ClaudeProcess>();
        var live = new Dictionary<string, LiveTab>();
        string previous = null;
        bool dirty = false;
        while (!owner.HasExited)
        {
            var processes = GetProcesses();
            var candidates = new Dictionary<string, ClaudeProcess>();
            foreach (var entry in processes.Values.Where(IsClaudeOrNode))
            {
                if (!Ancestors(entry.Pid, processes).Any(IsTerminal)) continue;
                var app = InspectProcess(entry, processes, probes);
                if (app.Interactive && (testProgram == null || string.Equals(app.Program, testProgram, StringComparison.OrdinalIgnoreCase))
                    && !candidates.ContainsKey(app.Slot)) candidates.Add(app.Slot, app);
            }
            foreach (var stale in probes.Keys.Where(pid => !processes.ContainsKey(pid)).ToArray()) probes.Remove(stale);
            foreach (var stale in live.Keys.Where(k => !candidates.ContainsKey(k)).ToArray()) live.Remove(stale);
            foreach (var stale in bindings.Keys.Where(k => !candidates.ContainsKey(k) && !SlotExists(k, processes)).ToArray())
            {
                bindings.Remove(stale);
                dirty = true;
            }

            var terminals = new HashSet<string>(candidates.Values.Select(k => k.Terminal));
            var tabs = ReadTabs(processes, terminals);
            var snapshot = new Dictionary<string, string>();
            var matched = new HashSet<string>();
            foreach (var pair in candidates.OrderBy(pair => pair.Value.CreatedAt).ThenBy(pair => pair.Key))
            {
                var slot = pair.Key;
                var app = pair.Value;
                TabBinding binding;
                bindings.TryGetValue(slot, out binding);
                LiveTab state;
                if (!live.TryGetValue(slot, out state))
                {
                    var used = new HashSet<int>(live.Values.Select(l => l.Color));
                    used.UnionWith(bindings.Where(b => b.Key != slot).Select(b => b.Value.Color));
                    int color = binding != null && Colors.Contains(binding.Color)
                        ? binding.Color : Colors.FirstOrDefault(f => !used.Contains(f));
                    if (color == 0) color = Colors[live.Count % Colors.Length];
                    state = new LiveTab { Color = color };
                    live[slot] = state;
                }
                var marker = CreateMarker(slot);
                var tab = MatchTab(tabs, app.Terminal, binding, marker, matched);
                var element = tab != null ? tab.Element : binding != null ? binding.Element : null;
                if (binding == null || binding.Element != element || binding.ClientId != app.Pid ||
                    binding.CreatedAt != app.CreatedAt)
                {
                    bindings[slot] = new TabBinding {
                        Element = element, Color = state.Color, ClientId = app.Pid, CreatedAt = app.CreatedAt
                    };
                    dirty = true;
                }
                if (tab != null)
                {
                    matched.Add(tab.Element);
                    var name = StripMarker(tab.Name);
                    if (name.Length > 0) state.Fallback = name;
                }
                var now = DateTime.UtcNow;
                var needsMarker = tab == null && tabs.Any(f => f.Terminal == app.Terminal) &&
                                  now - state.LastMarkerTime >= TimeSpan.FromSeconds(4);
                if (!state.ColorApplied || needsMarker || (tab != null && state.LastMarkerTime != DateTime.MinValue))
                {
                    var markerToSet = needsMarker ? marker : null;
                    var title = UpdateConsole(app, state, markerToSet, tab != null);
                    if (tab == null && !string.IsNullOrWhiteSpace(title)) state.Fallback = StripMarker(title);
                    if (needsMarker) state.LastMarkerTime = now;
                    if (tab != null && title != null) state.LastMarkerTime = DateTime.MinValue;
                }
                snapshot[slot] = state.Fallback ?? "";
            }
            if (dirty) dirty = !SaveBindings(bindingsPath, bindings);
            var data = Json.Serialize(snapshot);
            if (data != previous)
            {
                Console.WriteLine(data);
                Console.Out.Flush();
                previous = data;
            }
            Thread.Sleep(500);
        }
    }

    private static Tab MatchTab(List<Tab> tabs, string terminal, TabBinding binding,
                               string marker, HashSet<string> matched)
    {
        var candidates = tabs.Where(f => f.Terminal == terminal && !matched.Contains(f.Element));
        if (binding != null)
        {
            var existing = candidates.FirstOrDefault(f => f.Element == binding.Element);
            if (existing != null) return existing;
        }
        var titles = candidates.Where(f => f.Name.Contains(marker)).Take(2).ToArray();
        if (titles.Length == 1) return titles[0];
        var active = candidates.Where(f => f.PaneTitles.Count(t => t.Contains(marker)) == 1 &&
                                        f.PaneTitles.Count(t => Markers.IsMatch(t)) == 1).Take(2).ToArray();
        return active.Length == 1 ? active[0] : null;
    }

    private static string CreateMarker(string slot)
    {
        using (var sha = SHA256.Create())
        {
            var data = sha.ComputeHash(Encoding.ASCII.GetBytes(slot));
            var code = new StringBuilder("\u2063");
            foreach (byte b in data.Take(6))
                for (int bit = 0; bit < 8; bit++)
                    code.Append((b & (1 << bit)) == 0 ? '\u200b' : '\u200c');
            return code.Append('\u2063').ToString();
        }
    }

    private static string StripMarker(string name)
    {
        return Markers.Replace(name ?? "", "").Trim();
    }

    private static Dictionary<string, TabBinding> LoadBindings(string file)
    {
        try
        {
            var data = Json.Deserialize<Dictionary<string, TabBinding>>(File.ReadAllText(file));
            return data == null ? new Dictionary<string, TabBinding>() :
                data.Where(b => b.Value != null)
                    .ToDictionary(b => b.Key, b => b.Value);
        }
        catch (Exception ex)
        {
            if (!(ex is IOException || ex is UnauthorizedAccessException ||
                  ex is ArgumentException || ex is InvalidOperationException)) throw;
            return new Dictionary<string, TabBinding>();
        }
    }

    private static bool SaveBindings(string file, Dictionary<string, TabBinding> bindings)
    {
        string temporary = file + ".tmp";
        try
        {
            File.WriteAllText(temporary, Json.Serialize(bindings), new UTF8Encoding(false));
            if (File.Exists(file)) File.Replace(temporary, file, null);
            else File.Move(temporary, file);
            return true;
        }
        catch (Exception ex)
        {
            if (!(ex is IOException || ex is UnauthorizedAccessException)) throw;
            return false;
        }
    }

    private static List<Tab> ReadTabs(Dictionary<uint, ProcessEntry> processes, HashSet<string> terminals)
    {
        var result = new List<Tab>();
        if (terminals.Count == 0) return result;
        var owner = new Dictionary<uint, string>();
        foreach (var entry in processes.Values.Where(IsTerminal))
        {
            string terminal = ProcessIdentity(entry.Pid);
            if (terminal != null && terminals.Contains(terminal)) owner[entry.Pid] = terminal;
        }
        var windows = new List<KeyValuePair<IntPtr, string>>();
        EnumWindows((handle, _) =>
        {
            uint pid;
            GetWindowThreadProcessId(handle, out pid);
            string terminal;
            if (!owner.TryGetValue(pid, out terminal)) return true;
            var className = new StringBuilder(96);
            GetClassNameW(handle, className, className.Capacity);
            if (className.ToString() == "CASCADIA_HOSTING_WINDOW_CLASS")
                windows.Add(new KeyValuePair<IntPtr, string>(handle, terminal));
            return true;
        }, IntPtr.Zero);
        foreach (var pair in windows)
        {
            try
            {
                var window = AutomationElement.FromHandle(pair.Key);
                var panes = window.FindAll(TreeScope.Descendants,
                    new PropertyCondition(AutomationElement.ClassNameProperty, "TermControl"));
                string[] paneTitles = panes.Cast<AutomationElement>()
                    .Select(p => p.Current.HelpText ?? "").ToArray();
                var items = window.FindAll(TreeScope.Descendants,
                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.TabItem));
                foreach (AutomationElement f in items)
                {
                    object pattern;
                    if (!f.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern)) continue;
                    result.Add(new Tab {
                        Terminal = pair.Value, Element = pair.Value + "/" + String.Join(",", f.GetRuntimeId()),
                        Name = f.Current.Name ?? "",
                        PaneTitles = ((SelectionItemPattern)pattern).Current.IsSelected ? paneTitles : new string[0]
                    });
                }
            }
            catch (Exception ex)
            {
                if (!(ex is ElementNotAvailableException || ex is COMException || ex is InvalidOperationException)) throw;
            }
        }
        return result;
    }

    private static string UpdateConsole(ClaudeProcess app, LiveTab tab, string marker, bool connected)
    {
        if (CreatedAt(app.Pid) != app.CreatedAt || !AttachConsole(app.Pid)) return null;
        try
        {
            SetConsoleCtrlHandler(IntPtr.Zero, true);
            var buf = new StringBuilder(1024);
            GetConsoleTitleW(buf, (uint)buf.Capacity);
            string title = buf.ToString();
            string cleanTitle = Markers.Replace(title, "");
            if (marker != null && !title.Contains(marker))
                SetConsoleTitleW(cleanTitle + marker);
            else if (connected && Markers.IsMatch(title))
                SetConsoleTitleW(cleanTitle);
            if (!tab.ColorApplied) tab.ColorApplied = SetColor(tab.Color);
            return title;
        }
        finally { FreeConsole(); }
    }

    private static bool SetColor(int index)
    {
        using (var file = CreateFileW("CONOUT$", 0xc0000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero))
        {
            uint mode, currentMode;
            if (file.IsInvalid || !GetConsoleMode(file, out mode)) return false;
            uint vt = mode | 5;
            if (vt != mode && !SetConsoleMode(file, vt)) return false;
            try
            {
                uint count;
                string sequence = "\u001b[2;15;" + index.ToString(CultureInfo.InvariantCulture) + ",|";
                return WriteConsoleW(file, sequence, (uint)sequence.Length, out count, IntPtr.Zero) && count == sequence.Length;
            }
            finally
            {
                if (vt != mode && GetConsoleMode(file, out currentMode) && currentMode == vt) SetConsoleMode(file, mode);
            }
        }
    }

    private static ClaudeProcess InspectProcess(ProcessEntry entry, Dictionary<uint, ProcessEntry> processes,
                                  Dictionary<uint, ClaudeProcess> probes)
    {
        var createdAt = CreatedAt(entry.Pid);
        ClaudeProcess cached;
        if (probes.TryGetValue(entry.Pid, out cached) && cached.CreatedAt == createdAt) return cached;
        var result = new ClaudeProcess { Pid = entry.Pid, CreatedAt = createdAt };
        if (createdAt <= 0) return result;
        var ancestors = Ancestors(entry.Pid, processes).ToArray();
        var terminal = Array.FindIndex(ancestors, IsTerminal);
        if (terminal <= 0) return result;
        try
        {
            var commandLine = ReadCommandLine(entry.Pid);
            string[] args = SplitCommandLine(commandLine);
            if (args.Length == 0) return result;
            result.Program = args[0];
            result.IsClaude = entry.Exe.Equals("claude.exe", StringComparison.OrdinalIgnoreCase) ||
                args.Skip(1).Any(a => a.Replace('/', '\\').EndsWith(@"\@anthropic-ai\claude-code\cli.js", StringComparison.OrdinalIgnoreCase));
            result.Interactive = result.IsClaude &&
                !args.Skip(1).Any(a => a == "-p" || a == "--print" || a == "--headless" ||
                                      a == "--mcp-server" || a.StartsWith("--output-format", StringComparison.Ordinal));
            if (result.Interactive)
            {
                result.Slot = ProcessIdentity(ancestors[terminal-1].Pid);
                result.Terminal = ProcessIdentity(ancestors[terminal].Pid);
                result.Interactive = result.Slot != null && result.Terminal != null;
            }
            probes[entry.Pid] = result;
        }
        catch (Exception ex)
        {
            if (!(ex is ManagementException || ex is UnauthorizedAccessException || ex is COMException)) throw;
        }
        return result;
    }

    private static string ReadCommandLine(uint pid)
    {
        using (var searcher = new ManagementObjectSearcher(
            "SELECT CommandLine FROM Win32_Process WHERE ProcessId=" + pid.ToString(CultureInfo.InvariantCulture)))
        using (var results = searcher.Get())
            foreach (ManagementObject entry in results)
                using (entry) { return entry["CommandLine"] as string; }
        return null;
    }

    private static string[] SplitCommandLine(string entry)
    {
        if (string.IsNullOrEmpty(entry)) return new string[0];
        int count;
        var data = CommandLineToArgvW(entry, out count);
        if (data == IntPtr.Zero) return new string[0];
        try
        {
            var args = new string[count];
            for (int i = 0; i < count; i++) args[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(data, i * IntPtr.Size));
            return args;
        }
        finally { LocalFree(data); }
    }

    private static bool IsClaudeOrNode(ProcessEntry entry)
    {
        return entry.Exe.Equals("claude.exe", StringComparison.OrdinalIgnoreCase) ||
               entry.Exe.Equals("node.exe", StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsTerminal(ProcessEntry entry)
    {
        return entry.Exe.Equals("WindowsTerminal.exe", StringComparison.OrdinalIgnoreCase);
    }

    private static string TerminalSlot(uint pid, Dictionary<uint, ProcessEntry> processes)
    {
        var ancestors = Ancestors(pid, processes).ToArray();
        int terminal = Array.FindIndex(ancestors, IsTerminal);
        return terminal > 0 ? ProcessIdentity(ancestors[terminal-1].Pid) : null;
    }

    private static bool SlotExists(string slot, Dictionary<uint, ProcessEntry> processes)
    {
        uint pid;
        var parts = slot.Split(':');
        return parts.Length == 2 && uint.TryParse(parts[0], out pid) && TerminalSlot(pid, processes) == slot;
    }

    private static IEnumerable<ProcessEntry> Ancestors(uint pid, Dictionary<uint, ProcessEntry> processes)
    {
        ProcessEntry entry;
        for (int i = 0; i < 32 && processes.TryGetValue(pid, out entry); i++)
        {
            yield return entry;
            if (entry.ParentId == pid) yield break;
            pid = entry.ParentId;
        }
    }

    private static string ProcessIdentity(uint pid)
    {
        long start = CreatedAt(pid);
        return start > 0 ? pid.ToString(CultureInfo.InvariantCulture) + ":" + start.ToString(CultureInfo.InvariantCulture) : null;
    }

    private static long CreatedAt(uint pid)
    {
        using (var process = OpenProcess(0x1000, false, pid))
        {
            long start, end, kernel, userTime;
            return !process.IsInvalid && GetProcessTimes(process, out start, out end, out kernel, out userTime) ? start : 0;
        }
    }

    private static Dictionary<uint, ProcessEntry> GetProcesses()
    {
        var processes = new Dictionary<uint, ProcessEntry>();
        using (var handle = CreateToolhelp32Snapshot(2, 0))
        {
            var record = new ProcessEntry32 { Size = (uint)Marshal.SizeOf(typeof(ProcessEntry32)) };
            if (handle.IsInvalid || !Process32FirstW(handle, ref record)) return processes;
            do
            {
                processes[record.Pid] = new ProcessEntry { Pid = record.Pid, ParentId = record.ParentId, Exe = record.Exe };
            } while (Process32NextW(handle, ref record));
        }
        return processes;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct ProcessEntry32
    {
        public uint Size, Usage, Pid;
        public UIntPtr Heap;
        public uint Module, Threads, ParentId;
        public int Priority;
        public uint Flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Exe;
    }

    [DllImport("kernel32.dll")] private static extern SafeFileHandle CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern bool Process32FirstW(SafeFileHandle h, ref ProcessEntry32 record);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern bool Process32NextW(SafeFileHandle h, ref ProcessEntry32 record);
    [DllImport("kernel32.dll")] private static extern SafeFileHandle OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] private static extern bool GetProcessTimes(SafeFileHandle h, out long start, out long end, out long kernel, out long userTime);
    [DllImport("kernel32.dll")] private static extern bool AttachConsole(uint pid);
    [DllImport("kernel32.dll")] private static extern bool FreeConsole();
    [DllImport("kernel32.dll")] private static extern bool SetConsoleCtrlHandler(IntPtr handler, bool add);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern uint GetConsoleTitleW(StringBuilder s, uint count);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern bool SetConsoleTitleW(string title);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll")] private static extern bool GetConsoleMode(SafeFileHandle h, out uint mode);
    [DllImport("kernel32.dll")] private static extern bool SetConsoleMode(SafeFileHandle h, uint mode);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern bool WriteConsoleW(SafeFileHandle h, string text, uint count, out uint written, IntPtr reserved);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr CommandLineToArgvW(string entry, out int count);
    [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr address);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr extra);
    private delegate bool WindowCallback(IntPtr handle, IntPtr extra);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr handle, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassNameW(IntPtr handle, StringBuilder className, int count);
}
