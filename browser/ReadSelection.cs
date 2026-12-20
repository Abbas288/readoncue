using System;
using System.IO;
using System.Text;
using System.Diagnostics;
using System.Threading;
using System.Collections.Generic;
using System.Web.Script.Serialization;

class ReadSelection {
    // Keep in sync with player_root in reader_paths.py and the installer.
    static string PlayerRoot(string local) {
        string[] roots = {Path.Combine(local, "Claude-uppläsning"),
                          Path.Combine(local, "Claude Reader"), Path.Combine(local, "Read on Cue")};
        foreach (string root in roots)
            if (File.Exists(Path.Combine(root, "app", "ReadOnCue.exe"))) return root;
        for (int i = 0; i < roots.Length - 1; ++i)
            if (File.Exists(Path.Combine(roots[i], "app", "Claude-reader.exe"))) return roots[i];
        return Array.Find(roots, Directory.Exists) ?? roots[roots.Length - 1];
    }

    static int Main() {
        bool ok = false;
        string tmp = null, queued = null;
        try {
            var reader = new BinaryReader(Console.OpenStandardInput());
            int length = reader.ReadInt32();
            if (length < 2 || length > 1500000) throw new InvalidDataException();
            byte[] data = reader.ReadBytes(length);
            if (data.Length != length) throw new EndOfStreamException();
            var json = new JavaScriptSerializer();
            var item = json.Deserialize<Dictionary<string,object>>(new UTF8Encoding(false,true).GetString(data));
            string text = item["text"] as string, title = item[item.ContainsKey("title") ? "title" : "titel"] as string;
            if (String.IsNullOrWhiteSpace(text) || text.Length > 200000 || title == null || title.Length > 100 || !(item["sofie"] is bool)) throw new InvalidDataException();
            string local = Environment.GetEnvironmentVariable("LOCALAPPDATA") ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string root = PlayerRoot(local);
            string dir = Path.Combine(root, "browser-queue");
            Directory.CreateDirectory(dir);
            tmp = Path.Combine(dir,DateTime.UtcNow.Ticks.ToString("D19")+"-"+Guid.NewGuid().ToString("N")+".tmp");
            File.WriteAllBytes(tmp,data);
            queued = Path.ChangeExtension(tmp, ".json");
            File.Move(tmp, queued);
            Mutex widget;
            if (Mutex.TryOpenExisting("ClaudeLasUppGui", out widget)) {
                widget.Dispose();
            } else {
                string app = Path.Combine(root, "app", "ReadOnCue.exe");
                if (!File.Exists(app) && root != Path.Combine(local, "Read on Cue"))
                    app = Path.Combine(root, "app", "Claude-reader.exe");
                Process.Start(new ProcessStartInfo(app, "--background") {
                    WorkingDirectory = Path.GetDirectoryName(app), UseShellExecute = false, CreateNoWindow = true
                }).Dispose();
            }
            ok = true;
        } catch { if (queued != null && File.Exists(queued)) File.Delete(queued); } finally { if (tmp != null && File.Exists(tmp)) File.Delete(tmp); }
        var writer = new BinaryWriter(Console.OpenStandardOutput());
        byte[] response = Encoding.UTF8.GetBytes(ok ? "{\"ok\":true}" : "{\"ok\":false}");
        writer.Write(response.Length); writer.Write(response); writer.Flush();
        return ok ? 0 : 1;
    }
}
