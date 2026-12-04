using System;
using System.IO;

public static class CageMonoProbe
{
    public static int Main(string[] args)
    {
        if (args.Length != 1 || Type.GetType("Mono.Runtime") == null)
            return 51;
        File.WriteAllText(args[0], "CAGE_MONO_MANAGED_PASS\r\n");
        return 0;
    }
}
