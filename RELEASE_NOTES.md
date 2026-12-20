Apache Guacamole with Basaltwater's RDP and SSH configuration.

This packaging revision verifies the Apache server and client source signatures
and records both source SHA-256 digests in the package. The release job checks
the Debian package metadata and verifies that the published package matches the
artifact from the runtime-tested build.

Guacamole 1.6.0 packages from `bw4` include the
[upstream FreeRDP graphics initialization fix](https://github.com/apache/guacamole-server/pull/713)
for compatibility with newer FreeRDP 3 libraries. The package records the
backport's digest in its build metadata. Debian continues to supply FreeRDP.

Includes the native SSH client, terminal renderer and DejaVu fonts for browser shell
access. Runtime smoke checks negotiate both RDP and SSH, including SSH host
key pinning support. Authentication and fixed local destinations remain the
responsibility of the Basaltwater gateway.

Packages support Debian 13 (Trixie), amd64. The runtime is
built natively and checked in fresh Debian containers using only the declared
runtime dependencies. The package contains guacd, its private libraries, the
JavaScript client, upstream licenses, and build metadata.

Compilers, development headers, Java, Tomcat, and databases are not runtime
requirements. Basaltwater manages authentication and services separately;
installing this package alone does not start a service. The versioned Debian
package installs alongside earlier builds. Basaltwater can switch back to the
previous runtime if the new gateway fails to activate.
