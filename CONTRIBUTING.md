# Contributing to Cage

Cage is a community-oriented project focused on application compatibility, portability, software preservation and reducing proprietary platform lock-in.

## Ways to contribute

- Write and qualify application recipes.
- Improve application and gaming compatibility.
- Test and maintain compatibility runtimes.
- Improve graphics, audio and hardware support.
- Investigate application failures and missing dependencies.
- Improve security, performance and portability.
- Develop packaging and distribution infrastructure.
- Improve documentation and automated tests.
- Contribute to software and game preservation.

You do not need to modify Cage's core to contribute.

See [application onboarding](docs/application-onboarding.md) for writing and qualifying recipes and the [roadmap](docs/roadmap.md) for development priorities.

Before running integration tests or writing a new proof, follow the
[qualification storage guide](docs/qualification-lifecycle.md). Keep logs
and receipts separate from private stores, prefixes and build directories.
Scope outer producers and their consumers with the existing harness. Save
bundle receipts with the proof collector before automatic retirement.

## Development principles

- Prefer reproducible construction over manual configuration.
- Keep applications, runtimes and distribution formats independently replaceable.
- Build on existing open-source projects and contribute improvements upstream.
- Record exact sources, runtime identities and compatibility evidence.
- Do not claim compatibility without testing actual application behaviour.

Run the relevant tests before submitting changes. See [CI verification](docs/ci-verification.md).

Keep automatic installation out of advisory discovery. Do not add distribution or external submission steps without maintainer approval.

## Licensing and provenance

New Cage code is contributed under GPL-3.0-only unless a file carries a different reviewed SPDX identifier. By submitting a contribution, confirm that you wrote it or have authority to submit it on those terms.

Keep existing grants and notices attached to adapted material. Record its source path, immutable upstream revision, license, copyright holder and modifications. Flag inherited or generated material whose rights cannot be established.

Application recipes and compatibility knowledge may be shared independently of application payloads where permitted.

Do not commit restricted installers, private application inputs, production prefixes or uncleared prebuilt third-party payloads. A successful compatibility test does not establish redistribution rights.
