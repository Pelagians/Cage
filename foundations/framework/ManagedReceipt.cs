using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

internal static class ManagedReceipt
{
    [DllImport("kernel32", CharSet = CharSet.Unicode)]
    private static extern IntPtr GetModuleHandle(string name);

    public static int Main(string[] args)
    {
        if (args.Length != 4)
            return 2;
        if (args[0] == "framework")
        {
            using (var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full"))
            {
                if (key == null || Convert.ToInt32(key.GetValue("Release")) != int.Parse(args[1])
                    || GetModuleHandle("clr.dll") == IntPtr.Zero
                    || GetModuleHandle("coreclr.dll") != IntPtr.Zero)
                    return 3;
            }
        }
        else if (args[0] == "core" && (Environment.Version.ToString() != args[1]
                || GetModuleHandle("coreclr.dll") == IntPtr.Zero || IntPtr.Size != 8))
            return 4;
        else if (args[0] != "core")
            return 2;
        File.WriteAllText(args[2], args[0] + ":" + args[1] + ":" + IntPtr.Size + ":" + args[3]);
        return 37;
    }
}
