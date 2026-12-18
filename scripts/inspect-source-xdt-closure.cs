// Compile as Program.cs in a net10.0 console project in the pinned SDK.
// Use only the SDK's reference packs and an empty local NuGet feed.
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;
using System.Security.Cryptography;
using System.Text.Json;

var root = args.Single();
var assemblies = new List<object>();
var expectedXdtConsumers = new HashSet<string>
{
    "chocolatey", "Chocolatey.NuGet.PackageManagement",
};
var xdtDefinitions = 0;
foreach (var path in Directory.EnumerateFiles(root, "*", SearchOption.AllDirectories).Order())
{
    if (Path.GetExtension(path) is not (".exe" or ".dll"))
        continue;
    using var stream = File.OpenRead(path);
    using var pe = new PEReader(stream);
    if (!pe.HasMetadata)
        continue;
    var metadata = pe.GetMetadataReader();
    if (!metadata.IsAssembly)
        continue;
    var assembly = metadata.GetAssemblyDefinition();
    var name = metadata.GetString(assembly.Name);
    if (name == "Microsoft.Web.XmlTransform")
    {
        xdtDefinitions++;
        if (assembly.Version != new Version(0, 0, 0, 0) || !assembly.PublicKey.IsNil)
            throw new InvalidDataException("Unexpected XDT definition");
    }
    var references = metadata.AssemblyReferences.Select(handle =>
    {
        var reference = metadata.GetAssemblyReference(handle);
        return new
        {
            name = metadata.GetString(reference.Name),
            version = reference.Version.ToString(),
            publicKeyOrToken = Convert.ToHexStringLower(metadata.GetBlobBytes(reference.PublicKeyOrToken)),
        };
    }).ToArray();
    foreach (var reference in references.Where(reference => reference.name == "Microsoft.Web.XmlTransform"))
    {
        if (reference.version != "0.0.0.0" || reference.publicKeyOrToken.Length != 0 ||
            !expectedXdtConsumers.Remove(name))
            throw new InvalidDataException($"Unexpected XDT reference in {name}");
    }
    stream.Position = 0;
    assemblies.Add(new
    {
        file = Path.GetRelativePath(root, path),
        name,
        version = assembly.Version.ToString(),
        publicKey = Convert.ToHexStringLower(metadata.GetBlobBytes(assembly.PublicKey)),
        sha256 = Convert.ToHexStringLower(SHA256.HashData(stream)),
        references,
    });
}
if (xdtDefinitions != 1 || expectedXdtConsumers.Count != 0)
    throw new InvalidDataException("Source XDT and both known consumers must be present exactly once");
Console.WriteLine(JsonSerializer.Serialize(assemblies, new JsonSerializerOptions { WriteIndented = true }));
