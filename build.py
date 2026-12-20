#!/usr/bin/env python3
"""Build and check signed RDP/SSH Guacamole releases for Debian Trixie."""
from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
PACKAGE = "basaltwater-guacamole"
APACHE = "https://downloads.apache.org/guacamole"
APACHE_ARCHIVE = "https://archive.apache.org/dist/guacamole"
UPSTREAM_VERSION = r"1(?:\.(?:0|[1-9][0-9]{0,4})){2}"
BUILD_TAG = re.compile(rf"v{UPSTREAM_VERSION}-bw[1-9][0-9]{{0,4}}")
FREERDP_BACKPORT_TAG = "v1.6.0-bw4"
FREERDP_BACKPORT_PATCH = ROOT / "patches/guacamole-1.6.0-freerdp-post-connect.patch"
BUILD_PACKAGES = (
    "build-essential", "pkg-config", "dpkg-dev", "patch", "python3", "gpg", "gpg-agent", "nodejs",
    "libcairo2-dev", "libjpeg62-turbo-dev", "libpng-dev", "uuid-dev",
    "libssl-dev", "freerdp3-dev", "libwebp-dev", "libssh2-1-dev", "libpango1.0-dev",
)


@dataclass(frozen=True)
class Release:
    tag: str

    def __post_init__(self) -> None:
        if not BUILD_TAG.fullmatch(self.tag):
            raise ValueError("Expected a stable Guacamole 1.x build tag (vMAJOR.MINOR.PATCH-bwREVISION)")

    @property
    def build_version(self) -> str:
        return self.tag[1:]

    @property
    def upstream_version(self) -> str:
        return self.build_version.split("-", 1)[0]

    @property
    def order(self) -> tuple[int, ...]:
        return tuple(map(int, self.build_version.replace("-bw", ".").split(".")))

    @property
    def package_version(self) -> str:
        return self.build_version.replace("-bw", "-1+bw")

    @property
    def package_name(self) -> str:
        return f"{PACKAGE}-runtime-{self.build_version}"

    @property
    def prefix(self) -> Path:
        return Path("/opt") / PACKAGE / self.build_version

    @property
    def filename(self) -> str:
        return f"{self.package_name}_{self.package_version}_trixie_amd64.deb"


def run(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, check=False, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
    if result.returncode:
        raise RuntimeError(f"Command failed: {args!r}\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def architecture() -> str:
    arch = run("dpkg", "--print-architecture")
    if arch != "amd64":
        raise RuntimeError(f"Unsupported architecture: {arch}")
    return arch


def package_checksum(package: Path) -> str:
    with package.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return f"{digest}  {package.name}"


def verify_artifact(spec: Release, directory: Path) -> str:
    package = directory / spec.filename
    checksum = package_checksum(package)
    if (directory / f"{package.name}.sha256").read_text() != f"{checksum}\n":
        raise RuntimeError(f"Invalid checksum for {package.name}")
    fields = run("dpkg-deb", "--show", "--showformat=${Package}\\n${Version}\\n${Architecture}\\n",
                 str(package)).splitlines()
    if fields != [spec.package_name, spec.package_version, "amd64"]:
        raise RuntimeError(f"Unexpected Debian package metadata for {package.name}: {fields!r}")
    return checksum


def download(url: str, target: Path, limit: int) -> str:
    digest = hashlib.sha256()
    deadline = time.monotonic() + 600
    with urllib.request.urlopen(url, timeout=30) as response, target.open("xb") as output:
        size = 0
        while chunk := response.read1(1024 * 1024):
            size += len(chunk)
            if size > limit or time.monotonic() > deadline:
                raise RuntimeError("Apache download exceeded its bounds")
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest()


def latest_published_tag(tags: Iterable[str]) -> str:
    releases = (Release(tag) for tag in tags if BUILD_TAG.fullmatch(tag))
    newest = max(releases, key=lambda release: release.order, default=None)
    return newest.tag if newest else ""


def latest_release() -> Release:
    with tempfile.TemporaryDirectory(prefix="guacamole-index-") as directory:
        index = Path(directory) / "index.html"
        download(f"{APACHE}/", index, 256 * 1024)
        versions = re.findall(rf'href="({UPSTREAM_VERSION})/"', index.read_text())
    if not versions:
        raise RuntimeError("Apache did not list a stable Guacamole 1.x release")
    backport = Release(FREERDP_BACKPORT_TAG)
    return max((backport if version == backport.upstream_version else Release(f"v{version}-bw1")
                for version in versions), key=lambda release: release.order)


def download_source(release: Release, component: str, target: Path, keyring: Path) -> str:
    version = release.upstream_version
    name = f"guacamole-{component}-{version}.tar.gz"
    signature = target.with_suffix(".asc")
    for base in (APACHE, APACHE_ARCHIVE):
        url = f"{base}/{version}/source/{name}"
        try:
            digest = download(url, target, 32 * 1024 * 1024)
            download(f"{url}.asc", signature, 64 * 1024)
            break
        except urllib.error.HTTPError as error:
            if base == APACHE_ARCHIVE or error.code != 404:
                raise
            target.unlink(missing_ok=True)
            signature.unlink(missing_ok=True)
    run("gpg", "--no-options", "--batch", "--no-auto-key-retrieve", "--homedir", str(keyring),
        "--verify", str(signature), str(target))
    return digest


def extract_source(archive: Path, destination: Path) -> None:
    count = total = 0
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            count += 1
            total += member.size
            path = PurePosixPath(member.name)
            if (count > 10000 or total > 128 * 1024 * 1024
                    or path.is_absolute() or ".." in path.parts
                    or not (member.isdir() or member.isfile())):
                raise RuntimeError("Unsafe source archive")
            target = destination.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as input_file, target.open("xb") as output:
                    shutil.copyfileobj(input_file, output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
                os.utime(target, (member.mtime, member.mtime))


def dependencies(work: Path, release: Path, package: str) -> str:
    debian = work / "debian"
    debian.mkdir()
    (debian / "control").write_text(
        f"Source: {package}\n\nPackage: {package}\nArchitecture: any\n"
        "Description: Basaltwater Guacamole runtime\n"
    )
    binaries = [release / "sbin/guacd"]
    binaries.extend(path for path in (release / "lib").rglob("*.so*")
                    if path.is_file() and not path.is_symlink())
    shlibs = []
    for path in binaries:
        match = re.search(r"\(SONAME\).*\[(.+)\]", run("readelf", "-d", str(path)))
        if match and ".so." in match[1]:
            name, major = match[1].rsplit(".so.", 1)
            shlibs.append(f"{name} {major} {package}")
    local = debian / "shlibs.local"
    local.write_text("\n".join(shlibs) + "\n")
    result = run("dpkg-shlibdeps", "-O", f"-l{release / 'lib'}",
                 f"-L{local}", f"-x{package}",
                 *(f"-e{path}" for path in binaries), cwd=work)
    depends = result.removeprefix("shlibs:Depends=")
    if not result.startswith("shlibs:Depends=") or not depends or "\n" in depends:
        raise RuntimeError(f"Unexpected dependency metadata: {result}")
    return depends


def apply_server_patches(spec: Release, server: Path) -> dict[str, str]:
    backport = Release(FREERDP_BACKPORT_TAG)
    if spec.upstream_version != backport.upstream_version or spec.order < backport.order:
        return {}
    patch = FREERDP_BACKPORT_PATCH
    digest = hashlib.sha256(patch.read_bytes()).hexdigest()
    run("patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", str(patch), cwd=server)
    return {patch.name: digest}


def build(spec: Release) -> None:
    if "VERSION_CODENAME=trixie" not in Path("/etc/os-release").read_text():
        raise RuntimeError("Build inside Debian Trixie")
    arch = architecture()
    prefix = spec.prefix
    with tempfile.TemporaryDirectory(prefix="guacamole-build-") as directory:
        work = Path(directory)
        keyring = work / "keyring"
        keyring.mkdir(mode=0o700)
        keys = work / "KEYS"
        download(f"{APACHE}/KEYS", keys, 256 * 1024)
        run("gpg", "--no-options", "--batch", "--homedir", str(keyring), "--import", str(keys))
        sources = {}
        for component in ("server", "client"):
            archive = work / f"{component}.tar.gz"
            sources[component] = download_source(spec, component, archive, keyring)
            extract_source(archive, work)
        server = work / f"guacamole-server-{spec.upstream_version}"
        patches = apply_server_patches(spec, server)
        stage = work / "stage"
        release = stage / prefix.relative_to("/")
        print(f"Compiling Guacamole for {arch}", flush=True)
        run("./configure", f"--prefix={prefix}", "--with-rdp",
            "--without-vnc", "--with-ssh", "--without-telnet", "--with-terminal",
            "--without-pulse", "--without-vorbis", "--without-libavcodec",
            "--without-libavformat", "--without-libavutil", "--without-libswscale",
            "--disable-kubernetes", "--disable-guacenc", "--disable-guaclog",
            f"--with-freerdp-plugin-dir={prefix}/lib/freerdp3",
            "CFLAGS=-O2 -Wno-error=deprecated-declarations", cwd=server)
        run("make", "-j2", cwd=server)
        run("make", "install", f"DESTDIR={stage}", cwd=server)
        for protocol in ("rdp", "ssh"):
            if not (release / f"lib/libguac-client-{protocol}.so").is_file():
                raise RuntimeError(f"{protocol.upper()} support was not built")
        shutil.rmtree(release / "include")
        if (release / "lib/pkgconfig").exists():
            shutil.rmtree(release / "lib/pkgconfig")
        for path in release.rglob("*"):
            if path.suffix in {".a", ".la"}:
                path.unlink()
        client = work / f"guacamole-client-{spec.upstream_version}"
        modules = client / "guacamole-common-js/src/main/webapp/modules"
        ordered = [modules / "Namespace.js"]
        ordered.extend(path for path in sorted(modules.glob("*.js"))
                       if path.name != "Namespace.js")
        share = release / "share"
        share.mkdir(exist_ok=True)
        license_js = client / "guacamole-common-js/src/main/webapp/common/license.js"
        (share / "all.js").write_bytes(
            b"\n".join(path.read_bytes() for path in [license_js, *ordered]) + b"\n")
        run("node", "--check", str(share / "all.js"))
        for component, source in (("server", server), ("client", client)):
            for name in ("LICENSE", "NOTICE"):
                shutil.copyfile(source / name, share / f"{name}.{component}")
        depends = dependencies(work, release, spec.package_name) + ", fonts-dejavu-core"
        metadata = {"upstream_version": spec.upstream_version, "build_version": spec.build_version,
                    "package_version": spec.package_version, "sources": sources,
                    "architecture": arch, "distribution": "trixie",
                    "dependencies": depends,
                    "build_commit": os.environ.get("GUACAMOLE_BUILD_COMMIT", "local")}
        if patches:
            metadata["patches"] = patches
        (release / ".basaltwater-release.json").write_text(
            json.dumps(metadata, sort_keys=True) + "\n")
        control = stage / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(
            f"Package: {spec.package_name}\nVersion: {spec.package_version}\n"
            f"Architecture: {arch}\nSection: net\nPriority: optional\n"
            "Maintainer: Basaltwater <maintainers@basaltwater.invalid>\n"
            f"Depends: {depends}\n"
            "Homepage: https://github.com/bluehexagons/basaltwater-guacamole\n"
            "Description: RDP and SSH Guacamole runtime for Basaltwater\n"
            " Native guacd and JavaScript client; services are managed by Basaltwater.\n"
        )
        for path in [release / "sbin/guacd", *(release / "lib").rglob("*.so*")]:
            if path.is_file() and not path.is_symlink():
                run("strip", "--strip-unneeded", str(path))
        output = ROOT / "dist"
        output.mkdir(exist_ok=True)
        package = output / spec.filename
        run("dpkg-deb", "--root-owner-group", "--build", str(stage), str(package))
        checksum = package_checksum(package)
        (output / f"{package.name}.sha256").write_text(f"{checksum}\n")
        digest = checksum.split()[0]
        print(json.dumps({"file": package.name, "sha256": digest, "depends": depends}),
              flush=True)


def smoke(spec: Release) -> None:
    installed = run("dpkg-query", "-W", "-f=${binary:Package}\n").splitlines()
    if any(name.split(":")[0].endswith("-dev") or name == "build-essential"
           for name in installed):
        raise RuntimeError("Runtime image unexpectedly contains build dependencies")
    prefix = spec.prefix
    binaries = [prefix / "sbin/guacd", *(prefix / "lib").rglob("*.so*")]
    env = {**os.environ, "LD_LIBRARY_PATH": str(prefix / "lib")}
    for path in binaries:
        if path.is_file() and not path.is_symlink():
            result = subprocess.run(["ldd", str(path)], env=env, check=True,
                                    text=True, stdout=subprocess.PIPE)
            if "not found" in result.stdout:
                raise RuntimeError(f"Missing runtime library: {path}")
    version = subprocess.run([str(prefix / "sbin/guacd"), "-v"], env=env, check=True,
                             text=True, stdout=subprocess.PIPE).stdout
    if spec.upstream_version not in version:
        raise RuntimeError(f"Unexpected guacd version: {version}")
    with tempfile.TemporaryDirectory() as directory:
        daemon = subprocess.Popen(
            [str(prefix / "sbin/guacd"), "-f", "-b", "127.0.0.1", "-l", "41822",
             "-L", "error", "-p", str(Path(directory) / "guacd.pid")], env=env)
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    connection = socket.create_connection(("127.0.0.1", 41822), timeout=1)
                    break
                except OSError:
                    if daemon.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("guacd failed to listen")
                    time.sleep(0.1)
            connection.close()
            for protocol, required in (
                (b"rdp", (b"cert-fingerprints",)),
                (b"ssh", (b"host-key", b"enable-sftp", b"font-name")),
            ):
                with socket.create_connection(("127.0.0.1", 41822), timeout=10) as connection:
                    connection.sendall(b"6.select,3." + protocol + b";")
                    response = b""
                    while b";" not in response:
                        chunk = connection.recv(65536)
                        if not chunk or len(response) + len(chunk) > 65536:
                            raise RuntimeError(f"Invalid {protocol!r} handshake")
                        response += chunk
                    for argument in (b"VERSION_1_5_0", b"disable-copy", b"disable-paste", *required):
                        if argument not in response:
                            raise RuntimeError(f"{protocol!r} handshake missing {argument!r}")
        finally:
            daemon.terminate()
            try:
                daemon.wait(timeout=5)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait(timeout=5)
    print("Runtime dependency and RDP/SSH handshake checks passed", flush=True)


def container_build(engine: str, spec: Release) -> None:
    images = ("public.ecr.aws/docker/library/debian:trixie-slim",
              "mirror.gcr.io/library/debian:trixie-slim",
              "docker.io/library/debian:trixie-slim")
    for image in images:
        try:
            result = subprocess.run([engine, "pull", image], timeout=120, check=False)
        except subprocess.TimeoutExpired:
            continue
        if result.returncode == 0:
            break
    else:
        raise RuntimeError("Unable to pull Debian Trixie from any registry")
    for phase in ("build", "smoke"):
        name = f"guacamole-{phase}-{os.getpid()}"
        packages = BUILD_PACKAGES if phase == "build" else ("python3",)
        script = (
            "export DEBIAN_FRONTEND=noninteractive\n"
            "apt-get -o APT::Update::Error-Mode=any update -qq\n"
            f"apt-get install -y --no-install-recommends ca-certificates {' '.join(packages)}\n"
        )
        if phase == "smoke":
            script += f'apt-get install -y --no-install-recommends "/src/dist/{spec.filename}"\n'
        script += f"python3 build.py {phase} --tag {spec.tag}\n"
        try:
            subprocess.run(
                [engine, "run", "--rm", "--name", name, "--volume", f"{ROOT}:/src",
                 "--workdir", "/src", "--env", "SOURCE_DATE_EPOCH",
                 "--env", "GUACAMOLE_BUILD_COMMIT", image, "bash", "-euc", script],
                check=True, timeout=2400)
        finally:
            subprocess.run([engine, "rm", "-f", name], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "build", "smoke", "container-build", "latest-tag", "latest-published-tag", "verify-artifact",
    ))
    parser.add_argument("--engine", choices=("docker", "podman"), default="docker")
    parser.add_argument("--tag", type=Release, help="Select a stable upstream release and Basaltwater revision")
    args = parser.parse_args()
    if args.command == "latest-published-tag":
        print(latest_published_tag(sys.stdin.read().splitlines()))
        sys.exit()
    spec = args.tag or latest_release()
    if args.command == "latest-tag":
        print(spec.tag)
    elif args.command == "verify-artifact":
        print(verify_artifact(spec, ROOT / "dist"))
    elif args.command == "container-build":
        container_build(args.engine, spec)
    elif args.command == "build":
        build(spec)
    else:
        smoke(spec)
