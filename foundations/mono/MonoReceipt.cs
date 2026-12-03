using System;

internal static class MonoReceipt
{
    public static int Main(string[] args)
    {
        if (Type.GetType("Mono.Runtime") == null || args.Length != 1
            || args[0] != Environment.GetEnvironmentVariable("CAGE_RUN_ID"))
            return 51;
        Console.WriteLine("MONO:" + (IntPtr.Size * 8) + ":" + args[0]);
        return 37;
    }
}
