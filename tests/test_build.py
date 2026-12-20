from __future__ import annotations

import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import build


class SourceIntegrityTests(unittest.TestCase):
    def test_download_verifies_detached_signature_against_the_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = build.Release("v1.12.3-bw1")
            with patch.object(build, "download", side_effect=["source-digest", "signature-digest"]) as download, \
                    patch.object(build, "run") as command:
                digest = build.download_source(release, "server", root / "archive.tar.gz", root / "keys")
            self.assertEqual(digest, "source-digest")
            source_url = f"{build.APACHE}/1.12.3/source/guacamole-server-1.12.3.tar.gz"
            self.assertEqual([call.args[0] for call in download.call_args_list], [source_url, source_url + ".asc"])
            self.assertEqual(command.call_args.args[-3:], ("--verify", str(root / "archive.tar.asc"), str(root / "archive.tar.gz")))
            with patch.object(build, "download"), patch.object(build, "run", side_effect=RuntimeError("bad signature")):
                with self.assertRaisesRegex(RuntimeError, "bad signature"):
                    build.download_source(release, "server", root / "archive.tar.gz", root / "keys")

    def test_latest_release_sorts_stable_links_numerically(self):
        index = (b'<a href="1.9.1/">old</a><a href="1.10.0/">current</a>'
                 b'<a href="1.11.0-RC1/">candidate</a><a href="2.0.0/">unsupported major</a>')
        with patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(index)):
            release = build.latest_release()
        self.assertEqual(release.tag, "v1.10.0-bw1")
        self.assertEqual(release.filename, "basaltwater-guacamole-runtime-1.10.0-bw1_1.10.0-1+bw1_trixie_amd64.deb")

    def test_latest_published_tag_selects_the_highest_supported_build(self):
        tags = ["v1.10.0-bw2", "v1.9.9-bw20", "v1.10.0-bw10", "v1.11.0-rc1", "v2.0.0-bw1"]
        self.assertEqual(build.latest_published_tag(tags), "v1.10.0-bw10")
        self.assertEqual(build.latest_published_tag(tags[-2:]), "")
        self.assertEqual(build.latest_published_tag([]), "")

    def test_latest_release_selects_the_packaging_backport_until_apache_releases_a_fix(self):
        for index, expected in (
            (b'<a href="1.6.0/">current</a>', "v1.6.0-bw4"),
            (b'<a href="1.6.0/">old</a><a href="1.6.1/">current</a>', "v1.6.1-bw1"),
        ):
            with self.subTest(expected=expected):
                with patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(index)):
                    self.assertEqual(build.latest_release().tag, expected)

    def test_applies_and_records_the_backport_only_for_affected_new_builds(self):
        server = Path("/fixture/server")
        with patch.object(build, "run") as command:
            self.assertEqual(build.apply_server_patches(build.Release("v1.6.0-bw3"), server), {})
            self.assertEqual(build.apply_server_patches(build.Release("v1.6.1-bw1"), server), {})
            command.assert_not_called()
            for tag in ("v1.6.0-bw4", "v1.6.0-bw10"):
                patch_file = build.FREERDP_BACKPORT_PATCH
                result = build.apply_server_patches(build.Release(tag), server)
                self.assertEqual(result, {patch_file.name: hashlib.sha256(patch_file.read_bytes()).hexdigest()})
                command.assert_called_with("patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i",
                                           str(patch_file), cwd=server)

    def test_download_bounds_trickling_peer(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(b"x")):
                with patch.object(build.time, "monotonic", side_effect=[0, 601]):
                    with self.assertRaisesRegex(RuntimeError, "bounds"):
                        build.download(build.APACHE + "/KEYS", Path(directory) / "archive", 1024)

    def test_archive_rejects_paths_and_links(self):
        for name, kind in (("../escape", tarfile.REGTYPE),
                           ("/absolute", tarfile.REGTYPE),
                           ("link", tarfile.SYMTYPE),
                           ("hardlink", tarfile.LNKTYPE),
                           ("device", tarfile.CHRTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "archive.tar.gz"
                with tarfile.open(archive, "w:gz") as output:
                    entry = tarfile.TarInfo(name)
                    entry.type = kind
                    output.addfile(entry)
                with self.assertRaisesRegex(RuntimeError, "Unsafe"):
                    build.extract_source(archive, root / "source")

    def test_archive_preserves_generated_file_timestamps_and_executable_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "archive.tar.gz"
            with tarfile.open(archive, "w:gz") as output:
                entry = tarfile.TarInfo("server/configure")
                entry.size, entry.mode, entry.mtime = 1, 0o755, 1000
                output.addfile(entry, io.BytesIO(b"x"))
            build.extract_source(archive, root / "source")
            info = (root / "source/server/configure").stat()
            self.assertEqual(info.st_mtime, 1000)
            self.assertEqual(info.st_mode & 0o777, 0o755)


class ReleaseArtifactTests(unittest.TestCase):
    def test_verifies_only_the_package_for_the_selected_tag(self):
        spec = build.Release("v1.12.3-bw1")
        package_bytes = b"package fixture"
        digest = hashlib.sha256(package_bytes).hexdigest()
        metadata = f"{spec.package_name}\n{spec.package_version}\namd64"
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            package = dist / spec.filename
            package.write_bytes(package_bytes)
            (dist / "older.deb").write_bytes(b"different package")
            checksum_path = dist / f"{spec.filename}.sha256"
            checksum = f"{digest}  {spec.filename}"
            checksum_path.write_text(f"{checksum}\n")
            with patch.object(build, "run", return_value=metadata) as command:
                self.assertEqual(build.verify_artifact(spec, dist), checksum)
                self.assertEqual(command.call_args.args[-1], str(package))
            with patch.object(build, "run", return_value=metadata.replace("amd64", "arm64")):
                with self.assertRaisesRegex(RuntimeError, "Unexpected Debian package metadata"):
                    build.verify_artifact(spec, dist)
            for invalid_checksum in (f"{digest}  older.deb\n", f"{'0' * 64}  {spec.filename}\n"):
                checksum_path.write_text(invalid_checksum)
                with self.assertRaisesRegex(RuntimeError, "Invalid checksum"):
                    build.verify_artifact(spec, dist)


class RuntimeDependencyTests(unittest.TestCase):
    def test_dependency_scanning_includes_dynamically_loaded_rdp_library(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "release"
            (release / "sbin").mkdir(parents=True)
            (release / "lib").mkdir()
            (release / "sbin/guacd").touch()
            library = release / "lib/libguac-client-rdp.so.0.0.0"
            library.touch()
            plugin = release / "lib/guac-common-svc.so"
            plugin.touch()
            with patch.object(build, "run", side_effect=[
                "", " (SONAME) [libguac-client-rdp.so.0]",
                " (SONAME) [guac-common-svc.so]",
                "shlibs:Depends=libc6 (>= 2.41), libfreerdp3-3 (>= 3.15.0)"
            ]) as command:
                depends = build.dependencies(root, release, build.PACKAGE)
            self.assertIn("libfreerdp3-3", depends)
            self.assertIn(f"-e{library}", command.call_args.args)
            self.assertIn(f"-e{plugin}", command.call_args.args)
            self.assertIn(f"-x{build.PACKAGE}", command.call_args.args)

    def test_runtime_smoke_rejects_development_packages_before_running_binaries(self):
        with patch.object(build, "run", return_value="libc6:amd64\nfreerdp3-dev:amd64"):
            with self.assertRaisesRegex(RuntimeError, "build dependencies"):
                build.smoke(build.Release("v1.12.3-bw1"))

    def test_unsupported_architecture_has_no_build_fallback(self):
        for arch in ("arm64", "riscv64"):
            with self.subTest(arch=arch), patch.object(build, "run", return_value=arch):
                with self.assertRaisesRegex(RuntimeError, "Unsupported"):
                    build.architecture()


if __name__ == "__main__":
    unittest.main()
