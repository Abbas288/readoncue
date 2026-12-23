using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Automation;

// One request per invocation. The parent enforces a deadline for unresponsive providers.
internal static class SelectionBridge
{
    private const int Limit = 200000;

    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern bool GetGUIThreadInfo(uint thread, ref GuiInfo info);

    [StructLayout(LayoutKind.Sequential)]
    private struct GuiInfo
    {
        public int Size, Flags;
        public IntPtr Active, Focus, Capture, MenuOwner, MoveSize, Caret;
        public int Left, Top, Right, Bottom;
    }

    private static bool IsCurrent(IntPtr window, IntPtr focus)
    {
        var info = new GuiInfo { Size = Marshal.SizeOf(typeof(GuiInfo)) };
        return window != IntPtr.Zero && window == GetForegroundWindow()
            && GetGUIThreadInfo(0, ref info) && info.Active == window && info.Focus == focus;
    }

    // 0 = success, 1 = no readable selection, 2 = protected, 3 = too long, 4 = focus changed.
    internal static int ReadSelection(AutomationElement focused, AutomationElement root, out string text)
    {
        text = "";
        var element = focused;
        TextPattern provider = null;
        // A browser may place focus on a child of the document that owns the selection.
        for (int depth = 0; element != null && depth < 64; ++depth) {
            if (element.Current.IsPassword) return 2;
            object pattern;
            if (provider == null && element.TryGetCurrentPattern(TextPattern.Pattern, out pattern))
                provider = (TextPattern)pattern;
            if (Automation.Compare(element, root)) break;
            element = TreeWalker.RawViewWalker.GetParent(element);
        }
        if (element == null || !Automation.Compare(element, root)) return 4;
        if (provider == null) return 1;
        var ranges = provider.GetSelection();
        if (ranges == null) return 1;
        var result = new StringBuilder();
        foreach (var range in ranges) {
            string part = range.GetText(Limit + 1 - result.Length);
            if (String.IsNullOrEmpty(part)) continue;
            if (result.Length > 0) result.Append('\n');
            if (result.Length + part.Length > Limit) return 3;
            result.Append(part);
        }
        if (String.IsNullOrWhiteSpace(result.ToString())) return 1;
        text = result.ToString();
        return 0;
    }

    internal static void WriteSelection(string text)
    {
        var data = new UTF8Encoding(false).GetBytes(text);
        using (var output = Console.OpenStandardOutput()) output.Write(data, 0, data.Length);
    }

    [MTAThread]
    private static int Main(string[] args)
    {
        long window, focus;
        if (args.Length != 2 || !Int64.TryParse(args[0], out window) || !Int64.TryParse(args[1], out focus))
            return 4;
        try {
            var handle = new IntPtr(window);
            if (!IsCurrent(handle, new IntPtr(focus))) return 4;
            var root = AutomationElement.FromHandle(handle);
            var element = AutomationElement.FocusedElement;
            if (element == null || root == null) return 1;
            string text;
            int status = ReadSelection(element, root, out text);
            if (status != 0) return status;
            var current = AutomationElement.FocusedElement;
            if (current == null || !Automation.Compare(element, current)
                    || !IsCurrent(handle, new IntPtr(focus))) return 4;
            WriteSelection(text);
            return 0;
        } catch (Exception) {
            // Never copy data, dump provider exceptions or log selected text.
            return 1;
        }
    }
}
