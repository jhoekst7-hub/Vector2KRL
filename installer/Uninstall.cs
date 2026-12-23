using System;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Uninstall {
    [STAThread] static void Main() {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string manifest = Path.Combine(root, "installed-files.txt");
        if (!File.Exists(manifest)) { MessageBox.Show("The installation manifest is missing; no files were removed."); return; }
        if (MessageBox.Show("Remove Vector2KRL? Your profiles and settings will be kept.", "Uninstall Vector2KRL", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        try {
            foreach (string entry in File.ReadAllLines(manifest)) {
                string target = Path.GetFullPath(Path.Combine(root, entry));
                if (!target.StartsWith(root.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)) throw new IOException("Invalid manifest path");
                if (File.Exists(target)) File.Delete(target);
            }
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            string shortcut = Path.Combine(programs, "Vector2KRL.lnk");
            if (File.Exists(shortcut)) File.Delete(shortcut);
            Registry.CurrentUser.DeleteSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\Vector2KRL", false);
            File.Delete(manifest);
            // Python can generate bytecode after installation. Remove only its cache files;
            // preserve any unrelated files that a user placed in the installation folder.
            foreach (string cache in Directory.GetDirectories(root, "__pycache__", SearchOption.AllDirectories))
                foreach (string pyc in Directory.GetFiles(cache, "*.pyc", SearchOption.TopDirectoryOnly)) File.Delete(pyc);
            foreach (string d in Directory.GetDirectories(root, "*", SearchOption.AllDirectories).OrderByDescending(p => p.Length))
                if (!Directory.EnumerateFileSystemEntries(d).Any()) Directory.Delete(d);
            MessageBox.Show("Vector2KRL was removed. Your profiles and settings were kept. The uninstaller may remain in the installation folder.");
        } catch (Exception e) { MessageBox.Show("Uninstall was incomplete: " + e.Message, "Vector2KRL", MessageBoxButtons.OK, MessageBoxIcon.Error); }
    }
}
