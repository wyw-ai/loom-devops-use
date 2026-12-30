"""Exercise recipe isolation with fake compilers. No network or Docker required."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from providers import server_recipes as recipes
from sdk.contract import Refusal


COMMIT = "ae" * 20
IMAGE = "builders.example/loom@sha256:" + "a1" * 32
ELF = b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00" + COMMIT.encode() + recipes.CORE.encode()
ELF += b"path\tgithub.com/wyw-ai/loom-oi/cmd/ois\n"


class Recipes(unittest.TestCase):
    def setUp(self):
        space = TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.base = Path(space.name).resolve()
        self.source = self.base / "source"
        self.core = self.base / "core"
        self.work = self.base / "build"
        self.mod = self.base / "modules"
        for p in (self.source, self.core, self.work, self.mod):
            p.mkdir()
        (self.source / ".git").write_text("gitdir: must-not-copy", encoding="ascii")
        (self.source / "go.mod").write_text(
            "module example\nreplace github.com/wyw-ai/loom-core => ../loom-core\n", encoding="ascii")
        (self.core / "go.mod").write_text("module github.com/wyw-ai/loom-core", encoding="ascii")
        self.go = self.base / "go"
        self.go.touch()
        clean = dict(SystemRoot=os.environ.get("SystemRoot", ""), LOOM_TRUSTED_OIS_GO=str(self.go),
                     LOOM_GO_MODULE_CACHE=str(self.mod), LOOM_RA_BUILDER_IMAGE=IMAGE,
                     LOOM_OIS_BUILDER_IMAGE=IMAGE, GITHUB_TOKEN="fake", DOCKER_HOST="untrusted",
                     GOFLAGS="-toolexec=unsafe", RUSTC_WRAPPER="unsafe", LOOM_GITHUB_BINDINGS_FILE="test")
        self.enterContext(patch.dict(os.environ, clean, clear=True))
        self.enterContext(patch("providers.server_recipes.shutil.which", return_value=str(self.base / "docker")))
        self.enterContext(patch("providers.server_recipes.os.getuid", return_value=1001, create=True))
        self.run = self.enterContext(patch("providers.server_recipes.subprocess.run"))

    def build(self, slug=recipes.OI):
        return recipes.build(self.source, slug, COMMIT, self.core, self.work,
                             artifact="loom-harness" if slug == recipes.RA else "ois")

    def command(self):
        self.run.assert_called_once()
        (argv,), opts = self.run.call_args
        self.assertNotIn("fake", repr(opts))
        for field in ("GITHUB_TOKEN", "LOOM_GITHUB_BINDINGS_FILE", "GOFLAGS", "RUSTC_WRAPPER", "DOCKER_HOST"):
            self.assertNotIn(field, opts["env"])
        self.assertFalse(opts.get("shell"))
        self.assertEqual(opts["stdin"], subprocess.DEVNULL)
        self.assertTrue(opts["check"])
        self.assertFalse((self.work / "src/server/.git").exists())
        self.assertTrue((self.work / "src/loom-core/go.mod").is_file())
        return argv, opts

    def test_local_go_offline_with_explicit_admin_configuration(self):
        def compile_go(argv, **opts):
            Path(argv[argv.index("-o") + 1]).write_bytes(ELF)

        self.run.side_effect = compile_go
        self.assertEqual(self.build(), ELF)
        cmd, opts = self.command()
        self.assertEqual(cmd[:2], [str(self.go), "build"])
        self.assertEqual(cmd[-1], "./cmd/ois")
        self.assertIn("-mod=readonly", cmd)
        self.assertIn("-buildvcs=false", cmd)
        self.assertIn("main.coreCommit=" + recipes.CORE, cmd[cmd.index("-ldflags") + 1])
        self.assertIn("main.buildCommit=" + COMMIT, cmd[cmd.index("-ldflags") + 1])
        self.assertEqual(opts["cwd"], self.work / "src/server")
        for name, value in dict(GOENV="off", GOWORK="off", GOPROXY="off", CGO_ENABLED="0",
                                GOVCS="*:off", GOOS="linux", GOARCH="amd64", GOTOOLCHAIN="local").items():
            self.assertEqual(opts["env"][name], value)

    def test_oi_client_is_a_distinct_command_in_the_same_repository(self):
        client = ELF.replace(b"cmd/ois", b"cmd/oic")
        self.run.side_effect = lambda *a, **kw: (self.work / "out/oic").write_bytes(client)
        self.assertEqual(recipes.build(self.source, recipes.OI, COMMIT, self.core, self.work,
                                       artifact="oic"), client)
        argv, _ = self.command()
        self.assertEqual(argv[-1], "./cmd/oic")

    def test_oi_client_rejects_server_binary_and_wrong_repository(self):
        with self.assertRaisesRegex(Refusal, "unsupported_server_recipe"):
            recipes.build(self.source, recipes.RA, COMMIT, self.core, self.work, artifact="oic")
        self.run.assert_not_called()
        del os.environ["LOOM_TRUSTED_OIS_GO"]
        self.run.side_effect = lambda *a, **kw: (self.work / "out/oic").write_bytes(ELF)
        with self.assertRaisesRegex(Refusal, "invalid_server_binary"):
            recipes.build(self.source, recipes.OI, COMMIT, self.core, self.work, artifact="oic")
        argv, _ = self.command()
        self.assertEqual(argv[-2:], ["/out/oic", "./cmd/oic"])

    def test_rust_requires_isolated_offline_container_even_with_go_opt_in(self):
        def compile_ra(*args, **opts):
            binary = self.work / "out/target" / recipes.MUSL / "release/loom-harness"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(ELF)

        self.run.side_effect = compile_ra
        self.assertEqual(self.build(recipes.RA), ELF)
        cmd, opts = self.command()
        self.assertEqual(cmd[0], str(self.base / "docker"))
        self.assertEqual(cmd[cmd.index("--entrypoint") + 1], "cargo")
        self.assertEqual(cmd[cmd.index(IMAGE) + 1], "build")
        for arg in ("--network=none", "--pull=never", "--read-only", "--cap-drop=ALL", "--offline",
                    "--locked", "--release", "--security-opt=no-new-privileges", recipes.MUSL,
                    "LOOM_BUILD_COMMIT=" + COMMIT, "LOOM_CORE_COMMIT=" + recipes.CORE,
                    "loom-harness", "RUSTUP_TOOLCHAIN=1.96.1"):
            self.assertIn(arg, cmd)
        self.assertEqual(cmd.count("--mount"), 2)
        self.assertIn(f"type=bind,src={self.work / 'src'},dst=/src,readonly", cmd)
        self.assertNotIn(str(self.go), cmd)
        self.assertNotIn("ci/build.py", " ".join(cmd))

    def test_oi_defaults_to_isolation(self):
        del os.environ["LOOM_TRUSTED_OIS_GO"]
        self.run.side_effect = lambda *a, **kw: (self.work / "out/ois").write_bytes(ELF)
        self.assertEqual(self.build(), ELF)
        argv, _ = self.command()
        self.assertIn("CGO_ENABLED=0", argv)
        self.assertIn("GOPROXY=off", argv)
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "go")

    def test_reject_unpinned_image(self):
        os.environ["LOOM_RA_BUILDER_IMAGE"] = "cargo:latest"
        with self.assertRaisesRegex(Refusal, "server_build_image_required"):
            self.build(recipes.RA)
        self.run.assert_not_called()

    def test_missing_docker_never_executes_cargo_on_host(self):
        with patch("providers.server_recipes.shutil.which", return_value=None):
            with self.assertRaisesRegex(Refusal, "server_build_docker_unavailable"):
                self.build(recipes.RA)
        self.run.assert_not_called()

    def test_reject_unexpected_go_replace(self):
        (self.source / "go.mod").write_text("replace github.com/wyw-ai/loom-core => /other")
        with self.assertRaisesRegex(Refusal, "unexpected_server_dependency"):
            self.build()
        self.run.assert_not_called()

    def test_missing_binary_metadata(self):
        self.run.side_effect = lambda *a, **kw: (self.work / "out/ois").write_bytes(ELF[:64])
        with self.assertRaisesRegex(Refusal, "invalid_server_binary"):
            self.build()

    def test_no_unapproved_repo_or_stale_output(self):
        with self.assertRaisesRegex(Refusal, "unsupported_server_recipe"):
            self.build("random/loom-oi")
        with self.assertRaisesRegex(Refusal, "unsupported_server_recipe"):
            recipes.build(self.source, recipes.OI, "main", self.core, self.work, artifact="ois")
        (self.work / "old-output").touch()
        with self.assertRaisesRegex(Refusal, "invalid_server_build_path"):
            self.build()
        self.run.assert_not_called()

    def test_timeout_removes_only_the_container_started_for_this_build(self):
        cid = "e1" * 32

        def slow(argv, **opts):
            if "run" in argv:
                Path(argv[argv.index("--cidfile") + 1]).write_text(cid)
                raise subprocess.TimeoutExpired(argv, 1800)

        self.run.side_effect = slow
        with self.assertRaisesRegex(Refusal, "server_build_timeout"):
            self.build(recipes.RA)
        self.assertEqual(self.run.call_args.args[0][-3:], ["rm", "--force", cid])


if __name__ == "__main__":
    unittest.main()
