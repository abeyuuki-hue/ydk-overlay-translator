using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("YDK Overlay Translator")]
[assembly: AssemblyDescription("Windows 画面英語→日本語 原文同化フローティング翻訳ツール (Zero-Token WinRT OCR & In-Place Inpaint)")]
[assembly: AssemblyCompany("株式会社YDKリノベーション / やればできるこJAPAN株式会社")]
[assembly: AssemblyProduct("YDK Overlay Translator")]
[assembly: AssemblyCopyright("Copyright (C) 2026 YDK Renovation Inc. All rights reserved.")]
[assembly: AssemblyVersion("1.2.1.0")]
[assembly: AssemblyFileVersion("1.2.1.0")]

namespace YdkOverlayTranslator
{
    static class Program
    {
        private const string APP_VERSION = "1.2.1";

        private static void ExtractResourceIfNeeded(Assembly asm, string resourceName, string destPath)
        {
            using (Stream s = asm.GetManifestResourceStream(resourceName))
            {
                if (s == null) return;
                byte[] newBytes;
                using (MemoryStream ms = new MemoryStream())
                {
                    s.CopyTo(ms);
                    newBytes = ms.ToArray();
                }

                bool needWrite = true;
                if (File.Exists(destPath))
                {
                    try
                    {
                        byte[] existing = File.ReadAllBytes(destPath);
                        if (existing.Length == newBytes.Length)
                        {
                            needWrite = false;
                            for (int i = 0; i < existing.Length; i++)
                            {
                                if (existing[i] != newBytes[i])
                                {
                                    needWrite = true;
                                    break;
                                }
                            }
                        }
                    }
                    catch
                    {
                        needWrite = true;
                    }
                }

                if (needWrite)
                {
                    string dir = Path.GetDirectoryName(destPath);
                    if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                    {
                        Directory.CreateDirectory(dir);
                    }
                    File.WriteAllBytes(destPath, newBytes);
                }
            }
        }

        [STAThread]
        static int Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string scriptPath = Path.Combine(baseDir, "ydk_overlay_translator.py");

            // 1. If ydk_overlay_translator.py is not next to the .exe, extract embedded resources to %LOCALAPPDATA%\YDK_Overlay_Translator
            if (!File.Exists(scriptPath))
            {
                string localAppDir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "YDK_Overlay_Translator"
                );
                try
                {
                    if (!Directory.Exists(localAppDir))
                    {
                        Directory.CreateDirectory(localAppDir);
                    }
                    Assembly asm = Assembly.GetExecutingAssembly();
                    string extractedPy = Path.Combine(localAppDir, "ydk_overlay_translator.py");
                    string extractedPs1 = Path.Combine(localAppDir, "winrt_ocr_worker.ps1");

                    ExtractResourceIfNeeded(asm, "ydk_overlay_translator.py", extractedPy);
                    ExtractResourceIfNeeded(asm, "winrt_ocr_worker.ps1", extractedPs1);

                    if (File.Exists(extractedPy))
                    {
                        scriptPath = extractedPy;
                        baseDir = localAppDir;
                    }
                }
                catch
                {
                    // Fallback to YDK_System_Root path if available
                }
            }

            if (!File.Exists(scriptPath))
            {
                string fallback = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                    "マイドライブ", "YDK_System_Root", "02_Local_Agent", "YDK_Overlay_Translator", "ydk_overlay_translator.py"
                );
                if (File.Exists(fallback))
                {
                    scriptPath = fallback;
                    baseDir = Path.GetDirectoryName(fallback);
                }
                else
                {
                    MessageBox.Show(
                        "ydk_overlay_translator.py が見つかりません:\n" + scriptPath,
                        "YDK Overlay Translator v" + APP_VERSION,
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return 1;
                }
            }

            StringBuilder argBuilder = new StringBuilder();
            argBuilder.Append("\"").Append(scriptPath).Append("\"");
            bool isSelfTest = false;
            if (args != null && args.Length > 0)
            {
                foreach (string a in args)
                {
                    if (a == "--self-test") isSelfTest = true;
                    argBuilder.Append(" \"").Append(a).Append("\"");
                }
            }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = isSelfTest ? "python.exe" : "pythonw.exe";
            psi.Arguments = argBuilder.ToString();
            psi.WorkingDirectory = baseDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = !isSelfTest;

            try
            {
                Process.Start(psi);
                return 0;
            }
            catch
            {
                try
                {
                    psi.FileName = "python.exe";
                    Process.Start(psi);
                    return 0;
                }
                catch (Exception ex)
                {
                    MessageBox.Show(
                        "Python 実行環境 (pythonw.exe / python.exe) の起動に失敗しました。\nPython 3.10+ および Pillow, numpy がインストールされているか確認してください。\n\n詳細: " + ex.Message,
                        "YDK Overlay Translator v" + APP_VERSION,
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return 1;
                }
            }
        }
    }
}
