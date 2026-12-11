# Protected dependency qualification

The public `scripts/test-ordered-dependencies.py … --servicing` run builds
its own MSI, nested CABs, COM DLLs and EXE probes. It independently verifies
file state and recorded Windows API status. It does not require Microsoft's
installers or a private prefix.

## Input admissions requiring approval

| Case | Exact admission and approved use |
| --- | --- |
| Framework 4.8 | `ndp48-x86-x64-allos-enu.exe`, SHA-256 `95889d6de3f2070c07790ad6cf2000d33d9a1bdfc6a381725ab82ab1c314fd53`; origin and policy in `foundations/cfw/inputs.json`. Approve transfer to the protected worker, install and execute under the exact Stable Wine binding, and capture compact activation and removal receipts. |
| Framework 2.0–3.5 and 4.0 | Require an owner-supplied exact offline installer and prerequisite closure for each admitted target version and host architecture, including language/service pack and SHA-256. Online bootstrap packages and names such as `dotnet35` are not exact inputs. No cleared offline SHA-256 closure was identified here. |
| Mono → native Framework | Approve transfer and removal of the exact private Mono seed governed by `foundations/mono/qualification-policy.json`, plus the destination Framework input above. Record the seed seal, exact Wine image, MSI ProductCode, detected CLR identity and target architecture before the transition. |
| Exact private Mono consumer | Approve the specific Mono closure, signed bytes and promotion binding from `docs/managed-mono-qualification.md` and the private qualification workflow. Approval covers transfer to the protected worker and a local exported consumer run; no prefix or installer publication. |
| VC++ servicing | Approve installer bytes for VC++ 2010 SP1, 2012 Update 4, 2013 Update 5, and 2015–2022 (start with `14.44.35211`), separately for x86 and amd64 as supported. Require signed offline executables with verified publisher, file version and SHA-256 for both members of any proposed servicing pair before execution. |
| Chocolatey after runtime change | Approve the same initial and final managed closures and the exact `chocolatey.2.7.4.nupkg` (`aec2dbd6ce91b7378eb4a0c21524e748d30332ea856e898404999f77328bd504`). Use the pinned offline public payloads and version probes from `docs/managed-mono-qualification.md`; no public feed fallback. |

For each restricted lock the protected operator records
`cage.dependency-use-authorization/v1`, the exact lock SHA-256, operation
`install-and-run-on-linux-wine` and its independent owner review reference.
Work under the existing protected route and leave the current OCI/desktop
promotion identities unchanged.

## Procedure and acceptance

1. Verify trusted acquisition, media SHA-256, architecture and signer before
   staging. Record exact Wine manifest/config, foundation seal and app inputs.
   Run a clean control as well as a cloned transition case.
2. Record preflight managed/native activation before performing removal or
   replacement. Front-load an optional `preflight` prefix check and use the
   exact MSI ProductCode for MSI removal. Preserve the full native return
   code, Wine quiescence and post-operation state. A `3010` receipt records a
   restart request; production acceptance still requires a separately
   qualified restart/resume boundary.
3. After the transition, independently run PE32 and AMD64 managed probes,
   verify provider assemblies from the exact installed closure, and compare
   package/tool activation with the control. VC++ probes must import and
   use the admitted DLL names and record which provider loaded. For
   Chocolatey, verify the exact executable, package/shim behavior and
   uninstall/rollback after the managed change.
4. Retain lock, hashes, state transitions, process and tool outcomes, and
   failure reasons in protected evidence. Transfer only the approved compact
   result. No restricted installer, private application, or materialized
   prefix belongs in hosted CI artifacts.
