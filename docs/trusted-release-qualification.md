# Trusted release qualification

Qualified implementation source: `cb45cba9da2814e292e99abe0130d15e45a34c65`.
The ARM64EC shutdown repair is `156263e`; `cb45cba` also preserves the exact
previous runtime pin for existing sealed native bundles. Trusted delivery builds
on `a3f710c` and the existing baseline at `ba80078`. See
[trusted releases](trusted-releases.md) for usage and scope.

The subsequent [installed Asahi qualification](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/asahi-installed-qualification.md)
passed **48 native desktop sessions** on 16 KiB pages, with eight independently
verified signatures and unchanged existing application/recovery data. It uses
the same pinned FEX runtime, the shared document-mapping repair at `873b7cf`,
and proof-driver changes at `c8f3267`. The complete follow-up source suite passed
**579 tests and 197 subtests**. The earlier CI matrix below remains identified
by its original source revision; the Asahi report records each native input and
the later regression runs separately.

## Source and native transport checks

Python 3.13 with the optional `cryptography` dependency: **575 tests and 194
subtests passed**. Evidence: `.cage/onboarding/fex-compat-full-tests.log`.
Tests cover real Ed25519 signatures, public CLI key generation/create/fetch,
wrong keys, tampered metadata and cached payloads, exact-package proof binding,
canonical cache/document path boundaries, redirects before contact, bounded
downloads, interrupted-download retry, hardlink/symlink partial protection, low space,
stale sequences after rollback, runtime/profile changes, interruptions before
and after commit, protected storage diagnostics, foreign Flatpak commits before
helper execution, and both Podman image-ID representations. Additional tests
verify the actual pinned FEX DLL replacement, preservation of the original RPM
hardlink, refusal of altered source/DLL bytes, and read-only compatibility with
the exact previous runtime target. New builds still require the patched target;
unknown/mixed targets and cross-runtime prefix migration remain refused.

The bundled DLL rebuilt byte-for-byte from pinned source and compiler on Asahi
and in the [native ARM64 CI proof](https://github.com/Pelagians/Cage/actions/runs/39877572820).
The final wheel includes the DLL, provenance, notices, source patch and legacy
runtime lock. An existing sealed Notepad++ ARM bundle and its original immutable
carrier were verified and launch-planned without executing it or touching state.
Evidence: `.cage/onboarding/fex-wheel-check.json` and
`.cage/onboarding/fex-legacy-native-check.json`.

An actual **native OCI transport check passed on Asahi ARM64 / 16 KiB pages**.
It built a tiny disposable scratch image, inspected metadata without executing
its nonexistent entrypoint, saved/hashed/signed the archive, verified and loaded
it, checked immutable metadata, and recorded/read its installation. The test
found and fixed bare-vs-prefixed Podman JSON image IDs. Its image tags and
private key were removed after the check.

This was a **synthetic metadata/transport fixture, not a Wine or Windows
application proof**. Evidence:
`.cage/onboarding/trusted-native-oci-transport.{json,log}` and the local test
script alongside those files.

## Historical real-application delivery

The [original delivery matrix](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/trusted-release-qualification.md#native-application-delivery-matrix)
records the exact x86_64 and ARM64 application pairs, signatures, saved
settings and documents, and rollback observations. The [Asahi report](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/asahi-installed-qualification.md)
records the 16 KiB, X11, software-rendered scope, cross-login document mapping,
and low-storage refusal. Earlier artifacts, failure diagnostics and rollback
repair findings remain bound to the [original revisions](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/trusted-release-qualification.md#shutdown-repair-and-retained-failures).

Current delivery qualification uses synthetic capability and state probes
and the independently built private source-XDT pairs. See
[installed v2 qualification](capabilities/installed-release-qualification.md)
and [managed native foundations](managed-mono-qualification.md).
