# Protected dependency qualification

The public `scripts/test-ordered-dependencies.py … --servicing` run builds
its own MSI, nested CABs, COM DLLs and EXE probes. It independently verifies
file state and recorded Windows API status. It does not require Microsoft's
installers or a private prefix.

## Input admissions requiring approval

| Case | Exact admission and approved use |
| --- | --- |
| Framework 4.8 | `ndp48-x86-x64-allos-enu.exe`, SHA-256 `95889d6de3f2070c07790ad6cf2000d33d9a1bdfc6a381725ab82ab1c314fd53`; origin and policy in `foundations/framework/inputs.json`. Approve transfer to the protected worker, install and execute under the exact Stable Wine binding, and capture compact activation and removal receipts. |
| Framework 2.0–3.5 and 4.0 | Require an owner-supplied exact offline installer and prerequisite closure for each admitted target version and host architecture, including language/service pack and SHA-256. Online bootstrap packages and names such as `dotnet35` are not exact inputs. No cleared offline SHA-256 closure was identified here. |
| Mono → native Framework | Approve transfer and removal of the exact private Mono seed governed by `foundations/mono/qualification-policy.json`, plus the destination Framework input above. Record the seed seal, exact Wine image, MSI ProductCode, detected CLR identity and target architecture before the transition. |
| Exact private Mono consumer | Approve the specific Mono closure, signed bytes and promotion binding from `docs/managed-mono-qualification.md` and the private qualification workflow. Approval covers transfer to the protected worker and a local exported consumer run; no prefix or installer publication. |
| VC++ servicing | For `14.44.35211`, approve `VC_redist.x86.exe` SHA-256 `0c09f2611660441084ce0df425c51c11e147e6447963c3690f97e0b25c55ed64` and `VC_redist.x64.exe` SHA-256 `cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b`, from the Microsoft winget package manifests. Approve transfer and offline `/quiet /norestart` install in the protected Stable prefix and runtime DLL activation checks. Admit an independently pinned previous build if testing upgrade, and separate signed exact inputs for VC++ 2010 SP1, 2012 Update 4, 2013 Update 5. |
| Chocolatey after runtime change | Approve the same initial and final managed closures and the exact `chocolatey.2.7.4.nupkg` (`aec2dbd6ce91b7378eb4a0c21524e748d30332ea856e898404999f77328bd504`). Use the pinned offline public payloads and version probes from `docs/managed-mono-qualification.md`; no public feed fallback. |

For each restricted lock the protected operator records
`cage.dependency-use-authorization/v1`, the exact lock SHA-256, operation
`install-and-run-on-linux-wine` and its independent owner review reference.
Work under the existing protected route and leave the current OCI/desktop
promotion identities unchanged.

## Owner authorization checklist

Record five separate decisions for each proposed workload. A grant in one
row does not imply a grant in another.

| Decision | Record before proceeding |
| --- | --- |
| Exact acquisition | Approve the vendor or private origin, named file/build, architecture, signer and expected digest for every installer, prerequisite and private Mono payload. Where a complete older Framework closure is unavailable, supply and approve its exact inventory before retrieval. |
| Local installation and execution | Confirm the applicable terms permit installation, removal, servicing and execution under the pinned Wine/carrier and on the approved disposable prefix. Bind the authorization to the exact dependency lock and applicable foundation seal. |
| Protected-worker transfer | Name the approved private destination and operator; approve transfer of the exact files and private seals via a protected route. An operator's local-use approval does not permit a hosted CI upload. |
| Evidence retention | Approve location, access and retention policy. Default evidence consists of compact hashes, versions, observed state, exit/restart receipts and redacted logs. Explicitly approve any additional raw inputs, prefixes or full logs retained privately. |
| Public redistribution | Separate optional decision per exact release artifact, including notices, bundled binaries, license rights and corresponding-source closure. Leave this unchecked for the protected qualification unless independently cleared. |

## Native Framework construction

Use `cage plan RECIPE --local-foundation` to identify the exact construction
and `cage build RECIPE --local-foundation --foundation-offline` with the
verified vendor inputs and an explicit `--foundation-authorization` record.
The Framework record uses `cage.framework-authorization/v1`, an exact
`constructionSha256`, `operation: install-and-run-on-linux-wine`, and a
`reviewReference`. The record stays local and describes an independent
approval; it is not a grant. The input stack is verified before execution,
and qualification requires both PE architectures, native Framework and
independent CoreCLR, PowerShell/wrapper receipts and a package lifecycle.

The protected `framework-qualification.yml` workflow runs
`tests/smoke-native-framework.sh` on a dedicated rootless Podman worker.
Enroll the worker in `cage-framework-authorized`, restrict the
`framework-authorized-qualification` environment, and set the
`CAGE_FRAMEWORK_*` variables in that workflow for the authorized inputs.
Keep its local authorization and input directories off public CI. The
Framework 4.8 installer terms require an applicable Windows license and
restrict non-Windows redistribution; the source release grants neither.

## Procedure and acceptance

1. Verify trusted acquisition, media SHA-256, architecture and signer before
   staging. Record exact Wine manifest/config, foundation seal and app inputs.
   Run a clean control as well as a cloned transition case.
2. Record preflight managed/native activation before performing removal or
   replacement. Front-load an optional `preflight` prefix check and use the
   exact MSI ProductCode for MSI removal. Preserve the full native return
   code, Wine quiescence and post-operation state. A `3010` receipt records a
   restart request; production acceptance requires a runtime-specific
   independently checked post-restart effect. The public fixture's Wine
   RunOnce marker does not qualify Microsoft servicing.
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
