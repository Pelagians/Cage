# Source-XDT qualification and rights

The source package `Cage.Source.Xdt/3.0.0-source.d4d088b` is built from
`d4d088b6a9c793525b1a27a119cb66ba4587bb39`. Its package SHA-256 is
`85f4ddeb2d0b9afe923c3850f47a899f4fe677d05640b5692d7f55a3277595c8`.
The real loaded identity is unsigned `Microsoft.Web.XmlTransform,
Version=0.0.0.0, Culture=neutral, PublicKeyToken=null`, DLL SHA-256
`1b7f3668874d2dbbea34b42b6544a45ab0a8f26db748ce0fe88952c8507ca189`.
It does not satisfy or impersonate the signed vendor assembly identity.

The offline restore pins SDK image/config, upstream revisions, 20
archives and 16 project-resolution digests in
[`foundations/mono/source-xdt-chain-lock.json`](../../foundations/mono/source-xdt-chain-lock.json)
(SHA-256 `9e17cdf4355ca24ab243ab22a556ae598f652776e8fb80de3a47f210cbb26e42`).
The maintained open OCI and native producers use this lock and verify
the resulting assemblies before accepting a new construction. Put its
original archives and package feed in the private `--foundation-inputs`
directory along with the ordinary Mono inputs. Historical seals retain
their original assembly and construction identities.

Read the lock for the complete per-project dependency closure and source
archives. The intermediary `Chocolatey.NuGet.PackageManagement.dll`
(`02e2bb84b7a8e5735c778dc6c3ace969036f2947c5d45b3c2a95ab2ad4e53bc4`)
and rebuilt `chocolatey.dll`
(`148a9a08e2d111373b4dc4b5c1b72b74f3f160dbe8b3c4f96fb99348bd0135e4`)
reference the unsigned source assembly. Two locked offline builds
reproduced 26 output files. Independent PE closure inspection verified
both references; the reviewed feed did not include vendor XDT or published
Chocolatey NuGet packages. Use `scripts/inspect-source-xdt-closure.cs`
to verify the references and distinguish the historical vendor baseline.

| Research target | Observed |
| --- | --- |
| Stable OCI, exact `768cafe6…` carrier, private seal `af836e04f6dcd3311ad9849891765f9d8cf8108b035468957c3158f35f1e0086` | Cold producer with real PE32/AMD64, external PowerShell and Synchro; four `.install.xdt` cases with observed assembly; verified 7-Zip/jq install and restart, separate state, both uninstalls, jq upgrade and shim cleanup. Missing archive and manifest-tamper controls refused. |
| Native Linux x86_64 SDK sandbox (Wine base `2b7feee9…`, platform `92659297…`, SDK `b2da32d6…`, X11) | Fresh pinned MSI/Mono provisioning with rebuilt CLI, independent loader inventory, PE32/AMD64, external PowerShell/Synchro, managed host refusal, Chocolatey package lifecycle and automatic/open shim probes. Four real `.install.xdt` cases passed on the newly provisioned test clone. Verified the installed output assemblies and one source-derived XDT DLL. |

The native probe uses `scripts/qualify-source-xdt-native.sh` outside the
application builder, on an isolated exact Flatpak SDK checkout and
private display. Supply the existing pinned native export receipt, the
offline `build-identity.json`, the private producer stage (open shim
probes, source CLI, notices, exact dependencies) and the four hashed test
packages. The script derives provisioning and qualification commands from
the shared source. Its `cold` path provisions a fresh prefix.
`resume` reuses that exact provisioned prefix with a new probe clone;
`packages` reuses successful producer probes and runs only the transform
cases. Preserve original logs and do not mix evidence from these stages.
The earlier native SDK result does not qualify exported AppImage or
Flatpak consumers. Producer and workload receipts are needed for each
new exact runner or desktop construction.

The [pinned XDT source](https://github.com/dotnet/xdt/blob/d4d088b6a9c793525b1a27a119cb66ba4587bb39/LICENSE.txt)
uses Apache-2.0. Preserve its license and attribution. Apply source and binary notices for Chocolatey,
NuGet, Mono, the open shim and toolchain and their respective
dependencies. Retaining the original vendor-dependent definitions is
required for historical package resolution. Removing the vendor XDT
package and assembly from the experimental closure does not clear
other restricted inputs, prepared prefixes or inherited source for
redistribution. The [distribution readiness ledger](foundation-distribution-readiness.md)
remains applicable.
