# Basaltwater Guacamole binaries

This repository builds an RDP and SSH Apache Guacamole runtime for Basaltwater.
It builds from Apache's released source archives.
Basaltwater's authenticated Python gateway and systemd services live in the
[main repository](https://github.com/bluehexagons/basaltwater).

Packages support Debian 13 (Trixie) on amd64. They include
guacd, its private libraries, and the JavaScript client. Development headers,
static libraries, Java, Tomcat, and databases are omitted. Normal Debian shared
libraries are declared as package dependencies, allowing APT security updates.
The package alone does not configure or start services.

## Build and verification

The builder discovers stable releases from Apache's distribution index and
verifies the detached OpenPGP signatures of both source archives in an isolated
keyring using the [Guacamole release keys](https://downloads.apache.org/guacamole/KEYS).
Build metadata records both source hashes. The builder rejects unsafe archive
entries, enables RDP and SSH terminal support, checks the JavaScript client, and
derives runtime package dependencies using dpkg-shlibdeps. Builds run natively
on amd64 in Debian containers.

Starting with `v1.6.0-bw4`, Guacamole 1.6.0 builds apply the
[upstream FreeRDP compatibility fix](https://github.com/apache/guacamole-server/pull/713)
after verifying the Apache source archives. This moves graphics initialization
to the post-connect callback while retaining the 1.6.0 channel setup. Package
metadata records the backport's SHA-256 alongside the source archive hashes.
Guacamole 1.6.1 and later build from their own upstream sources.

Each package is then installed into a fresh Debian container. Verification
checks for missing libraries, confirms that no development packages were
installed, and exercises the native daemon's RDP and SSH protocol negotiation.
SSH terminal rendering includes Pango and DejaVu fonts. VNC, Telnet, Kubernetes,
SFTP services, recording tools and audio codecs are not configured by the builder.
Basaltwater's gateway restricts connections and disables transfer channels.

Run the package build from the root of this repository. For installer and
gateway integration, use your checkout of the linked Basaltwater repository.

For a local native build with Docker:

    python3 -m unittest discover -s tests
    python3 build.py container-build

For Podman, add --engine podman. Build dependencies stay inside the temporary
container. Distribution output goes into dist/. SOURCE_DATE_EPOCH and the build
commit are recorded or applied when provided. Debian dependency updates can
change binaries, so this is not a promise of bit-for-bit reproducibility.

## Publishing

Run the **Guacamole binaries** workflow manually on `main` to check for a new
stable Apache Guacamole 1.x release or a packaging revision selected by the
builder. The workflow publishes a newer build after the native build and smoke
checks pass. New Apache releases start at `vMAJOR.MINOR.PATCH-bw1`. Pushes to
`main` build and verify the latest supported release.
For a packaging-only rebuild, tag the reviewed commit with the next `bw`
revision. Tag CI builds, verifies, and publishes that version. The workflow
checks the package metadata and compares the package SHA-256 with the build job's
result before publishing. It leaves published releases in place. If a draft
already uses the intended tag, review that draft before retrying the release job.

Basaltwater selects a release with its GitHub API asset SHA-256 and downloads
that specific asset. Each new binary build has its own Debian package name so
the currently active runtime can stay installed through activation and recovery.
Unsupported platforms fail explicitly.
Historical arm64 assets are retained in earlier releases; arm64 is unsupported
and no longer built or tested.

[Daily monitoring](MONITORING.md) covers upstream releases, security advisories,
and package download verification in the Basaltwater integration digest.

## Licensing

The build tooling is licensed under Apache License 2.0. The upstream runtime
retains Apache's LICENSE and NOTICE files in the package's share directory.
Apache Guacamole is a project of the Apache Software Foundation; these builds
are distributed by Basaltwater.
