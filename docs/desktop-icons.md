# Desktop icons for Flatpak and AppImage

Cage selects an icon when publishing the app. Omit `desktop.icon` for automatic
selection. To choose your own, add **one** of the following examples to the
existing `desktop` section. The same recipe works for both formats.

## Choose the artwork

For a vector file next to your recipe, use a relative path.

```yaml
desktop:
  icon: ./artwork/game.svg
```

Keep assets under the recipe directory. Absolute host paths, parent traversal
and symlinks are rejected. Changing the local bytes changes the recipe's
revision inputs. Cage records the digest and saves the bytes in the build
bundle, so a later export can work without the original file.

For a dependency lock, keep the recipe under the workspace. Run
`cage dependency lock` on the original recipe. The lock includes the file
digest in the normalized manifest and, for nested recipes, a portable
`recipeDirectory` relative to the workspace. You can move the whole workspace
and store the lock separately. Keep the same layout beneath the new root.
Replay verifies and snapshots the file before construction. If an older lock
only names a local file, review its bytes and regenerate the lock and its
SHA-256. Locks without a local file need no conversion.

For artwork installed by the Windows application, use an absolute path on
its C drive. Cage resolves the spelling against the verified installation.

```yaml
desktop:
  icon: 'C:\Games\Example\Resources\Game.ico'
```

To select a particular group of icons in an EXE or DLL, use its zero-based
`index`. Each group may contain multiple sizes. Omit `index` for the first group.

```yaml
desktop:
  icon:
    path: C:/Games/Example/Resources.dll
    index: 1
```

For an online thumbnail, use a direct HTTPS image URL and replace the example
digest with the SHA-256 of the exact file you reviewed. Use a public URL
without private tokens. The recipe and export metadata include the URL.

```yaml
desktop:
  icon:
    url: https://example.org/artwork/thumbnail.jpg
    sha256: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    fit: cover
    padding: 6%
    background: "#162033"
```

Prepare the image in the build workspace before building.

```sh
cage sources prepare recipes/game.cage.yaml --icon-only --workspace .
cage sources verify recipes/game.cage.yaml --workspace .
```

With unresolved dependency markers, use `--icon-only` on the original recipe.
This validates the desktop input without expanding the dependency catalog.
Normal portable archive preparation also prepares the icon. Use `--icon-only`
for a recipe whose application inputs you stage separately. Only explicit
preparation downloads artwork. Cage checks HTTPS redirects and the digest,
then caches the image under `sources/.cage-icons/<sha256>` in the workspace.
For a disconnected build and export, also prepare the signed Flatpak remote,
pinned runtime deployments, native payload and any AppImage tools in advance.
Cage checks an existing remote and its pins locally. Missing inputs can still
require network access during ordinary runtime preparation.

Verification and builds read the cache offline. Exports read the sealed
snapshot. Launching the app requires no icon download.

Both `path` and `url` accept the same layout options. A digest is optional for
`path`. If a requested icon is missing, ambiguous, invalid or has a different
digest, Cage reports an error. Remove the override to restore automatic selection.

| Option | Default | Effect |
| --- | --- | --- |
| `fit` | `contain` | Keep the whole image centered or use `cover` for a centered square crop. |
| `padding` | `0%` | Inset each edge by a whole percentage from `0%` through `49%`. |
| `background` | `transparent` | Fill the canvas with transparency, `"#RRGGBB"` or `"#RRGGBBAA"`. |

## Inspect a build

Run the following on a verified desktop build bundle, before exporting.

```sh
cage inspect icons ./out/game-1.0 --preview ./choices.png
```

The JSON report identifies the selected source, method, SHA-256, format,
dimensions and rendered sizes. It also lists decoded alternatives and excluded
paths. The optional PNG highlights the selection in green. With no filename,
`--preview` writes `cage-icons.png`. It refuses to overwrite a file. To choose
another candidate, copy its Windows path into the recipe and rebuild.

## Automatic selection

1. Use explicit icon locations from local Desktop or Start Menu shortcuts
   targeting the declared executable. Cage reads local paths and icon indices
   from [Shell Link data](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-shllink/6813269d-0cc8-4be2-933f-e96e8e3412dc)
   without launching a shortcut. Conflicting shortcuts defer to the executable.
2. Read the first usable group at index zero in `launch.entrypoint`.
3. Look for an ICO matching the executable, desktop name or app directory,
   followed by other matching image formats.
4. Try conventional names such as `icon`, `gameicon`, `appicon` and `logo`.
5. Try a single remaining ICO. When equally ranked files conflict or no usable
   candidate remains, keep Cage's document SVG.

Cage checks the executable directory, common artwork subdirectories and nearby
nested ICOs. It also looks one level up for typical `bin`, `x64` and similar
layouts. Setup, update, crash and uninstall filenames are excluded from
automatic sidecar selection. Discovery is bounded to 64 shortcuts of up to
64 KiB each, 32 candidates and a 320 MiB candidate read budget. A recipe
path can select files elsewhere on the installed C drive.

## Publishing and limits

Install Cage with its Linux dependencies on the publisher. SVG rendering also
needs the system Cairo library. Decoding uses Pillow for PNG, JPEG, WebP, BMP,
ICNS and ICO. Cage reads Windows resources directly. It preserves native square
frames at standard sizes and fills missing sizes from the largest visible frame.
PE icon groups and ICO files admit up to 64 entries. An invisible entry does
not hide a usable duplicate. Automatic discovery skips an empty group.
Images are limited to 16 MiB, 8,192 pixels per side and 16 megapixels.
Local EXE and DLL inputs can be up to 256 MiB.

SVG support covers static paths, basic shapes, groups, gradients, clipping and
simple inline presentation styles. Use a viewBox or explicit dimensions.
Cage fits the source viewport into the padded square. Explicit pixel dimensions
set its aspect ratio. With relative or missing dimensions the viewBox supplies
the ratio. The SVG's own `preserveAspectRatio` controls alignment and scaling
inside that viewport. Cage applies `contain` or `cover` to the whole viewport.
Native renderers can differ in antialiasing at fractional pixel edges.
Convert text to paths and export plain SVG. Scripts, embedded images,
stylesheets, external references and unsupported elements are rejected.
The SVG limit is 1 MiB and 4,096 elements.

Every generated size must retain visible artwork after fitting and padding,
before the background is added. If a crop removes the subject or fine details
disappear at a small size, explicit selection fails with the affected size.
Try `contain`, less padding or a simpler image. Automatic discovery skips the
unusable candidate and continues to the next choice or the document icon.

Flatpak installs the themed PNGs, including 64, 128 and 256 pixels, and a
scalable SVG for vector artwork. AppImage uses the same SVG or the 256-pixel
PNG for the desktop entry and `.DirIcon`. Existing installations receive the
change with a new export and update or reinstall. Standalone AppImage menu
entries keep the installed baseline icon through generation changes. Managed
release launchers follow the imported release. Launch needs no image decoder.

[Shared Flatpak publishers](shared-flatpak.md) can set `recipe_dir` and
`workspace` on `stage_application` for local files and prepared downloads.
For installed paths, the file must be present in a supplied, pinned portable
EXE or ZIP. The ZIP reader considers up to 4,096 entries and 64 MiB per binary.
A first-launch installation with no publisher copy needs a recipe asset for
custom artwork. Check distribution rights for icons even if the app itself
uses extra-data or user-supplied media.
