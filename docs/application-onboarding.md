# Write and qualify an application recipe

Cage uses the same recipe and ordered build graph for container, Flatpak and
AppImage targets. Declare exact sources, installation actions, launch options,
and any desktop permissions or managed-state paths. Keep application media
outside the source tree unless its redistribution is cleared.

1. Pin the publisher URL and SHA-256. `cage sources prepare` can acquire a
   declared redistributable HTTPS archive up to 128 MiB; specify `--source-id`
   for multiple sources. Acquire restricted installers separately and stage
   them at the declared paths. Build and launch do not fetch the application
   archive implicitly.
2. Use the existing `files`, `install`, `registry`, `dll`, `check` and other
   [ordered modules](ordered-modules.md). Use `cage plan` to inspect the resolved
   graph and `cage bundle verify` after materialization.
3. Build for the target you plan to deliver. For example, from a checkout:

   ```sh
   recipe=recipes/notepadplusplus-portable.cage.yaml
   cage sources prepare "$recipe" --stage-name notepadplusplus-portable
   cage build "$recipe" --target flatpak --output dist/desktop
   bundle=dist/desktop/notepadplusplus-portable-8.8.8
   cage bundle verify "$bundle"
   cage export flatpak "$bundle" --output dist/notepadplusplus.flatpak
   cage export appimage "$bundle" --allow-host-access --output dist/notepadplusplus.AppImage
   ```

   Build an independent container bundle for `cage run` or `cage export oci`.
   Review [Flatpak](desktop-exports.md) and [AppImage](appimage-exports.md)
   permissions separately.
4. Qualify the exported artifact in fresh state. Observe the real process exit
   and independently verify output bytes, installed state, or GUI behavior.
   For managed updates, declare only the application's actual user settings and
   document paths in `desktop.updates`. Exercise relaunch, data preservation,
   update and exact rollback against the retained predecessor. A successful
   build alone does not establish compatibility.

Core CI uses Notepad++ for real desktop behavior and 7-Zip and jq for installer,
package and output checks. Small Windows probes cover Cage's storage, runtime
migration, dependency and permission contracts. A new compatibility workload
needs a pinned recipe and expected observations; it does not need a driver
class or a new workflow. See [CI verification](ci-verification.md).

## Adopting tracked legacy state

## Community application recipes

Application recipes are intended to be independently maintainable, shareable and reusable across compatible Cage targets.

A community recipe should record:

- Exact application identity and version.
- Verified source identities and acquisition requirements.
- Compatibility runtime and architecture.
- Ordered installation and configuration operations.
- Required dependencies and permissions.
- Expected application behaviour and qualification results.
- Known limitations and unresolved compatibility issues.

Recipes should avoid unnecessary application-specific changes to Cage's core. Generally useful compatibility improvements should be contributed upstream where appropriate.

Proprietary application payloads must remain separate from publicly shared recipes unless redistribution is authorized. Where permitted, recipes may describe construction using authorized vendor downloads, original installation media or user-provided files.

A recipe's existence does not establish compatibility. Qualification must identify the exact runtime, target and application version tested.

The planned public recipe and distribution ecosystem is described in the [roadmap](roadmap.md).

Use the existing explicit `cage migrate flatpak|appimage` operation with the
exact previous package and adjacent receipt. The managed baseline must match
its application version, runtime, architecture and desktop ID. Tracked native
container state uses `cage run ... --state-dir PATH --state-action migrate`.
Cage retains an independent snapshot, verifies selected settings and documents,
and commits only after a successful trial and Wine shutdown. Unknown or
untracked prefixes are refused. See [export updates](export-updates.md) and
[runtime migrations](runtime-migrations.md) for recovery and rollback.

[Pre-beta application experiments and exact artifacts](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/application-onboarding-qualification.md)
remain evidence for the revisions and packages they tested.
