"""tools/pip_install.py (OpenSSL for cryptography where PyPI has no wheel: Intel Macs since cryptography 49), the
updater using it, and snaplab/tls.py (root certificates for python.org's Python on a Mac)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from snaplab import tls  # noqa: E402
from snaplab import update_runner as ur  # noqa: E402

spec = importlib.util.spec_from_file_location("pip_install", ROOT / "tools" / "pip_install.py")
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class DecisionTest(unittest.TestCase):
    """When the script builds OpenSSL: only when the newest cryptography has no wheel here and none is installed."""

    def decide(self, *, nt=False, installed=False, index=done(0, "cryptography (51.0.0)\nAvailable versions: 51.0.0, 50.0.2\n"),
               wheel=False):
        calls = []

        def fake_pip(*args, **kw):
            calls.append(args)
            if args[0] == "index":
                return index
            return done(0 if wheel else 1)
        with patch.object(pi, "pip", side_effect=fake_pip), patch.object(pi, "has_module", return_value=installed), \
                patch.object(pi.os, "name", "nt" if nt else "posix"):
            return pi.cryptography_to_build(), calls

    def test_an_intel_mac_without_a_wheel_builds_the_newest(self):
        version, calls = self.decide()
        self.assertEqual(version, "51.0.0")
        dry = calls[1]
        self.assertIn("--only-binary=:all:", dry)
        self.assertIn("--dry-run", dry)
        self.assertIn("cryptography==51.0.0", dry, "the newest itself, not whatever older version has a wheel")

    def test_a_computer_with_a_wheel_is_left_to_pip(self):
        self.assertIsNone(self.decide(wheel=True)[0])

    def test_windows_and_an_installed_cryptography_are_left_alone(self):
        version, calls = self.decide(nt=True)
        self.assertIsNone(version)
        self.assertEqual(calls, [], "no pip call at all on Windows")
        version, calls = self.decide(installed=True)
        self.assertIsNone(version)
        self.assertEqual(calls, [])

    def test_when_pip_cannot_say_it_is_left_to_pip(self):
        self.assertIsNone(self.decide(index=done(1, "", "ERROR: no network"))[0])
        self.assertIsNone(self.decide(index=done(0, "something else\n"))[0])


def fake_source(version: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = b"#!/usr/bin/env perl\n"
        info = tarfile.TarInfo(f"openssl-{version}/Configure")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = fake_source("9.9.9")
        (self.base / "src.tar.gz").write_bytes(self.source)
        self.spec = {"version": "9.9.9", "url": (self.base / "src.tar.gz").as_uri(),
                     "sha256": hashlib.sha256(self.source).hexdigest()}
        self.prefix = self.base / "venv" / "openssl-9.9.9"
        self.steps = []

    def tearDown(self):
        self.tmp.cleanup()

    def fake_step(self, cmd, cwd, env, what):
        self.steps.append((cmd, env.get("MACOSX_DEPLOYMENT_TARGET")))
        self.assertTrue((Path(cwd) / "Configure").is_file(), "runs in the unpacked, checked source")
        if cmd[:2] == ["make", "install_sw"]:
            (self.prefix / "lib").mkdir(parents=True)
            (self.prefix / "lib" / "libcrypto.a").write_bytes(b"")
            (self.prefix / "include" / "openssl").mkdir(parents=True)
            (self.prefix / "include" / "openssl" / "ssl.h").write_text("")

    def build(self, **kw):
        with patch.object(pi, "run_step", side_effect=self.fake_step), patch.object(pi, "say"), \
                patch.object(pi, "build_tools_missing", return_value=kw.get("missing", [])), \
                patch.object(pi.sys, "platform", kw.get("platform", "darwin")), \
                patch.object(pi.platform, "machine", return_value=kw.get("machine", "x86_64")), \
                patch.object(pi.platform, "mac_ver", return_value=("13.7.8", ("", "", ""), "x86_64")), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MACOSX_DEPLOYMENT_TARGET", None)
            return pi.build_openssl(self.prefix, self.spec)

    def test_an_intel_mac_gets_static_openssl_for_its_own_macos(self):
        self.assertEqual(self.build(), self.prefix)
        configure, target = self.steps[0]
        self.assertEqual(configure[:3], ["perl", "Configure", "darwin64-x86_64-cc"])
        self.assertIn("no-shared", configure)
        self.assertIn(f"--prefix={self.prefix}", configure)
        self.assertIn("--libdir=lib", configure)
        self.assertEqual(target, "13.0", "built for the Mac's own macOS (Ventura)")
        self.assertEqual([s[0][:2] for s in self.steps[1:]], [["make", "-j" + str(max(1, os.cpu_count() or 1))],
                                                            ["make", "install_sw"]])
        self.assertEqual((self.prefix / pi.COMPLETE).read_text().strip(), self.spec["sha256"])
        env = pi.build_env(self.prefix)
        self.assertEqual(env["OPENSSL_DIR"], str(self.prefix))
        self.assertEqual(env["OPENSSL_STATIC"], "1")

    def test_a_finished_build_is_used_again_and_a_stopped_one_is_made_again(self):
        self.build()
        self.steps.clear()
        self.build()
        self.assertEqual(self.steps, [], "the finished folder is used as it is")
        (self.prefix / pi.COMPLETE).unlink()
        (self.prefix / "half-built").write_text("x")
        self.build()
        self.assertEqual(len(self.steps), 3)
        self.assertFalse((self.prefix / "half-built").exists(), "a folder without the mark is cleared first")

    def test_linux_lets_configure_find_the_target(self):
        self.build(platform="linux")
        configure, target = self.steps[0]
        self.assertEqual(configure[2], "no-shared")
        self.assertIsNone(target)

    def test_a_changed_download_is_refused(self):
        self.spec["sha256"] = "0" * 64
        with self.assertRaises(pi.BuildError) as e:
            self.build()
        self.assertIn("SHA-256", str(e.exception))
        self.assertEqual(self.steps, [], "nothing from it was run")

    def test_missing_build_tools_say_what_to_install(self):
        with self.assertRaises(pi.BuildError) as e:
            self.build(missing=["Apple's Command Line Tools"])
        self.assertIn("xcode-select --install", str(e.exception))


class MainTest(unittest.TestCase):
    def run_main(self, argv, *, version="51.0.0", build=None):
        calls = []

        def fake_pip(*args, env=None, capture=True):
            calls.append((args, env))
            return done(0)
        build = build or (lambda prefix: prefix)
        with patch.object(pi, "cryptography_to_build", return_value=version), \
                patch.object(pi, "build_openssl", side_effect=build), patch.object(pi, "pip", side_effect=fake_pip), \
                patch("builtins.print"):
            code = pi.main(argv)
        return code, calls

    def test_pip_builds_cryptography_against_the_openssl_built_here(self):
        code, calls = self.run_main(["--disable-pip-version-check", "-r", "requirements.txt"])
        self.assertEqual(code, 0)
        (args, env), = calls
        self.assertEqual(args, ("install", "--disable-pip-version-check", "-r", "requirements.txt"))
        self.assertEqual(env["OPENSSL_DIR"], str(Path(sys.prefix) / f"openssl-{pi.OPENSSL['version']}"))
        self.assertEqual(env["OPENSSL_STATIC"], "1")

    def test_with_a_wheel_pip_runs_as_before(self):
        code, calls = self.run_main(["-q", "-r", "requirements.txt"], version=None)
        self.assertEqual(calls, [(("install", "-q", "-r", "requirements.txt"), None)])

    def test_forced_build_for_a_check_on_linux(self):
        code, calls = self.run_main(["--build-cryptography", "-r", "requirements.txt"], version=None)
        (args, env), = calls
        self.assertEqual(args, ("install", "--no-binary=cryptography", "-r", "requirements.txt"))
        self.assertEqual(env["OPENSSL_STATIC"], "1")

    def test_an_openssl_that_cannot_be_built_stops_before_pip(self):
        def fail(prefix):
            raise pi.BuildError("building OpenSSL needs make")
        code, calls = self.run_main(["-r", "requirements.txt"], build=fail)
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])


class UpdaterUsesItTest(unittest.TestCase):
    def runner(self, root: Path, data: Path):
        plan = {"id": "u1", "root": str(root), "data_dir": str(data), "requirements_changed": True,
                "python": sys.executable, "from": {"version": "1.3.2"}, "to": {"version": "1.3.3"}, "git": "git"}
        return ur.Runner(plan)

    def test_the_new_versions_helper_installs_the_requirements(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = Path(tmp) / "app", Path(tmp) / "data"
            (root / "tools").mkdir(parents=True)
            (root / "requirements.txt").write_text("cryptography\n")
            (root / "tools" / "pip_install.py").write_text("")
            seen = []
            with patch.object(ur, "run", side_effect=lambda cmd, **kw: seen.append((cmd, kw)) or done(0)):
                self.runner(root, data).packages()
            (cmd, kw), = seen
            self.assertEqual(cmd, [sys.executable, str(root / "tools" / "pip_install.py"),
                                   "--disable-pip-version-check", "-r", "requirements.txt"])
            self.assertEqual(kw["timeout"], 3600, "room for OpenSSL and cryptography on an older Mac")

    def test_a_version_without_it_uses_pip_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, data = Path(tmp) / "app", Path(tmp) / "data"
            root.mkdir()
            (root / "requirements.txt").write_text("cryptography\n")
            seen = []
            with patch.object(ur, "run", side_effect=lambda cmd, **kw: seen.append(cmd) or done(0)):
                self.runner(root, data).packages()
            self.assertEqual(seen, [[sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r",
                                     "requirements.txt"]])


class MacRootCertificatesTest(unittest.TestCase):
    def paths(self, cafile, capath=None):
        return types.SimpleNamespace(cafile=cafile, capath=capath)

    def test_python_orgs_python_without_its_certificates_gets_certifis_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "certs"
            empty.mkdir()
            env = {}
            with patch.object(tls.ssl, "get_default_verify_paths",
                              return_value=self.paths(str(Path(tmp) / "cert.pem"), str(empty))):
                bundle = tls.use_bundle_without_roots("darwin", env)
        self.assertTrue(bundle and Path(bundle).is_file(), bundle)
        self.assertEqual(env["SSL_CERT_FILE"], bundle)

    def test_a_python_with_roots_and_other_systems_are_left_alone(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            pem = f.name
        try:
            env = {}
            with patch.object(tls.ssl, "get_default_verify_paths", return_value=self.paths(pem)):
                self.assertIsNone(tls.use_bundle_without_roots("darwin", env), "Homebrew's Python has its file")
            with patch.object(tls.ssl, "get_default_verify_paths", return_value=self.paths(None)):
                self.assertIsNone(tls.use_bundle_without_roots("win32", env))
                self.assertIsNone(tls.use_bundle_without_roots("linux", env))
                mine = {"SSL_CERT_FILE": "/etc/mine.pem"}
                self.assertIsNone(tls.use_bundle_without_roots("darwin", mine), "a file the user chose stays")
                self.assertEqual(mine["SSL_CERT_FILE"], "/etc/mine.pem")
            self.assertEqual(env, {})
        finally:
            os.unlink(pem)


if __name__ == "__main__":
    unittest.main()
