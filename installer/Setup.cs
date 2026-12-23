using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Setup {
    [STAThread] static void Main(string[] args) {
        bool smoke = args.Length == 2 && args[0] == "--extract-for-test";
        string root = smoke ? Path.GetFullPath(args[1]) : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Vector2KRL");
        if (!smoke && MessageBox.Show("Install Vector2KRL for this Windows user?\n\nLocation: " + root + "\n\nTesseract OCR and Ghostscript are separate optional installations.", "Vector2KRL Setup", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return;
        if (Directory.Exists(root)) {
            string[] existing = Directory.GetFileSystemEntries(root);
            // Windows cannot remove a running uninstaller; permit its harmless remnant.
            if (existing.Length != 0 && !(existing.Length == 1 && String.Equals(existing[0], Path.Combine(root, "Uninstall.exe"), StringComparison.OrdinalIgnoreCase))) {
                if (!smoke) MessageBox.Show("The installation folder is not empty. Remove the previous installation or choose a clean Windows account before installing.", "Vector2KRL Setup"); Environment.ExitCode = 1; return;
            }
        }
        try {
            Directory.CreateDirectory(root);
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (var zip = new ZipArchive(payload, ZipArchiveMode.Read)) {
                foreach (var item in zip.Entries) {
                    string dest = Path.GetFullPath(Path.Combine(root, item.FullName.Replace('/', Path.DirectorySeparatorChar)));
                    if (!dest.StartsWith(root.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)) throw new IOException("Invalid package path");
                    if (String.IsNullOrEmpty(item.Name)) { Directory.CreateDirectory(dest); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(dest));
                    item.ExtractToFile(dest, item.FullName == "Uninstall.exe");
                }
            }
            if (smoke) return;
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(shellType);
            string link = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Vector2KRL.lnk");
            dynamic shortcut = shell.CreateShortcut(link);
            shortcut.TargetPath = Path.Combine(root, "runtime", "pythonw.exe");
            shortcut.Arguments = "\"" + Path.Combine(root, "app", "app_launcher.pyw") + "\"";
            shortcut.WorkingDirectory = Path.Combine(root, "app");
            shortcut.Description = "Vector2KRL";
            shortcut.Save();
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\Vector2KRL")) {
                key.SetValue("DisplayName", "Vector2KRL");
                key.SetValue("DisplayVersion", "0.1.0");
                key.SetValue("UninstallString", "\"" + Path.Combine(root, "Uninstall.exe") + "\"");
                key.SetValue("InstallLocation", root);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
            MessageBox.Show("Vector2KRL is installed. Open it from the Start menu.", "Vector2KRL Setup");
        } catch (Exception e) { if (smoke) { try { File.WriteAllText(args[1] + ".error.log", e.ToString()); } catch { } } else MessageBox.Show("Installation failed: " + e.Message + "\n\nThe installation folder may contain partial files.", "Vector2KRL Setup", MessageBoxButtons.OK, MessageBoxIcon.Error); Environment.ExitCode = 1; }
    }
}
