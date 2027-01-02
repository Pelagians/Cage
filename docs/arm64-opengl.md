# ARM64 WoW64 OpenGL explicit flush

The optional producer step below rebuilds only `aarch64-unix/opengl32.so`.
It applies one Wine source patch to three different builds. Each has a different
Unix call table shared with its Windows DLLs. Never swap the modules between runners.

When a 32-bit application cannot address a driver mapping, Wine can expose a
temporary buffer. For explicit flushes, copy each requested range into the driver
mapping before the existing GL flush. Keep unflushed bytes out of the unmap
copy and skip the initial read for write-only explicit maps. Readable mappings
retain their initial data. Ordinary maps, direct driver mappings and Vulkan
mappings keep their original paths. This does not select a graphics backend,
change FEX settings or change installed or default runtimes.

## Reproduce offline

Use a fresh, writable, unsealed copy of the selected runner. Verify its provider
release first. Use the archive URLs and SHA-256 values in
[the source lock](../runtime/vendor/wine-opengl/source.json), with these local names.

| Key | Runner | Wine DLL directory under runner root | Source archives |
| --- | --- | --- | --- |
| wine | Wine Staging 11.20 after Cage's native exit repair | lib64/wine-wow64/wine | wine.tar.gz |
| soda | Soda 11.0-10 | lib/wine | soda.tar.gz |
| ge | GE-Proton11-20 | files/lib/wine | ge.tar.gz and custom.tar.gz |

The [Soda release](https://github.com/bottlesdevs/wine/tree/75ceacbc281484a46704131ed3c338fbd08d3d3c)
and GE use distinct Valve Wine revisions. The GE build also applies the listed
GE hotfixes to the relevant Unix and header files in order. Omitting them leaves
the call tables 11 entries short. Both Valve builds generate Vulkan headers
from their local XML inputs.

Run on aarch64 Fedora 44 with Python 3.14, GNU tar, patch, Git, gcc
16.2.1-3.fc44, binutils 2.46.1-1.fc44 and glibc-devel 2.43-10.fc44.
A different toolchain may produce a different digest and will then be refused.

```sh
python3 scripts/rebuild-wine-opengl.py wine "$staging/lib64/wine-wow64/wine" "$archives" --stage
python3 scripts/rebuild-wine-opengl.py soda "$soda/lib/wine" "$archives" --stage
python3 scripts/rebuild-wine-opengl.py ge "$ge/files/lib/wine" "$archives" --stage
```

Use `--output fresh-file.so` instead of `--stage` to reproduce without
replacing the staged file. The helper checks the five runner inputs, patch,
sources, both exported table sizes and exact result. It runs the same C probe
before and after patching. An unpatched build must reproduce the missing
range write (exit 7). The patched build must pass (exit 0). Stage only before
inventory, signing and export. Give derived artifacts distinct identities and
retain their hashes. Discard the staged copy to roll back.

The patch to Wine's `dlls/opengl32/unix_wgl.c` is LGPL-2.1-or-later.
Copyright 1999 Lionel Ulmer and 2005 Raphael Junqueira. Keep the provider
notices, corresponding sources, build inputs and patch with any derived
distribution. The helper ships no third-party binaries. Validate the rest of
the runner separately, including translation compatibility on the target host.
