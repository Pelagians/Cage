# Decision 0010: Compatibility Policy Layer

Date: 2026-07-01

Status: accepted

## Decision

Cage supports a first-class `compatibility` recipe block for Wine application
images. It describes policy above Wine's loader internals.

Supported v0 fields:

```yaml
compatibility:
  arch: win64
  windowsVersion: win10
  graphics:
    backend: auto
  dllPolicy:
    d3d11: native,builtin
    d3dcompiler_47: native
    mscoree: disabled
    mshtml: disabled
  env:
    WINEDEBUG: "-all"
```

Legacy `config.wine.arch`, `config.wine.windowsVersion`, `config.wine.dllOverrides`, `config.graphics`, and `config.env` are normalized into the same policy, but explicit `compatibility` fields override legacy config.

## Implemented behavior

Cage now:

- normalizes compatibility policy into `schemaVersion: cage.compatibility-policy/v0`;
- rejects unsupported graphics backends, DLL policy values, env names, and architecture/window-version values;
- compiles DLL policy to deterministic `WINEDLLOVERRIDES`;
- applies `WINEARCH` before prefix creation on supported targets;
- applies `winecfg -v <windowsVersion>` after prefix initialization;
- records the requested policy in `manifest.cage.json`, `metadata/graph.json`, provenance, OCI artifact metadata, run plans, and the OCI app launcher path;
- propagates the same policy when running bundles and exported app images.

## Boundary

Cage should expose compatibility intent, not raw implementation internals. `dllPolicy` supports stable native/builtin/disabled choices. Explicit DLL load ordering, loader traces, COM timing controls, per-function hooks, and automatic fixup engines remain advanced/debug/research territory until concrete app failures require them.

New builds accept only the default renderer (`graphics` omitted or `backend:
auto`). The old backend and fallback values remain readable as stored requests.
They did not install or select a renderer. Renderer intent is separate from
X11, XWayland, native Wayland, and Selkies display support. A planned grant,
installed input, observed driver, and exact-target qualification are different
facts.

The typed global DLL policy applies at launch. New recipes cannot combine it
with raw `WINEDLLOVERRIDES`. Build-time changes belong in ordered `dll` modules.
The native source-XDT construction keeps its builtin `mscoree` requirement.

## Reasoning

Founder/operator experience says harder Windows applications often need deliberate graphics backend and DLL override policy. Testing hard apps against a generic Wine image produces weak evidence; Cage needs to compile declared compatibility policy into the artifact before collecting compatibility results.

## Rejected alternatives

- Keep compatibility controls as speculative future work.
- Expose raw DLL load-order lists as primary schema.
- Hide all policy in unstructured shell scripts.
- Treat graphics backend as runtime-only state instead of artifact metadata.

## Review triggers

Review this decision when adding runtime capability metadata, compatibility profiles, automatic runtime selection, COM/UIA automation bridges, prefix diffing, or VM fallback.
