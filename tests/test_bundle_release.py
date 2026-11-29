import hashlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import bundle_release as br  # noqa: E402


class BundleReleaseTests(unittest.TestCase):
    def test_semver_helpers(self) -> None:
        self.assertEqual(br.parse_semver("v1.2.3"), (1, 2, 3))
        self.assertEqual(br.parse_semver("1.2.3"), (1, 2, 3))
        self.assertIsNone(br.parse_semver("v1.2.3-rc1"))
        self.assertIsNone(br.parse_semver("v0.0.1-patches"))
        self.assertEqual(br.bump_semver(None, "micro"), "v0.0.1")
        self.assertEqual(br.bump_semver(None, "minor"), "v0.1.0")
        self.assertEqual(br.bump_semver("v1.2.3", "micro"), "v1.2.4")
        self.assertEqual(br.bump_semver("v1.2.3", "minor"), "v1.3.0")
        self.assertEqual(br.bump_semver("v1.2.3", "major"), "v2.0.0")

    def test_find_fw_bundle_name_full_vs_patches_only(self) -> None:
        assets = [
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0-patch.zip",
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip",
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.ufw",
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.htp",
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.patch.json",
            "SHA256SUMS",
        ]
        self.assertEqual(
            br.find_fw_bundle_name(assets, patches_only=False),
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip",
        )
        self.assertEqual(
            br.find_fw_bundle_name(assets, patches_only=True),
            "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0-patch.zip",
        )
        self.assertEqual(
            br.find_patch_json_assets(assets),
            ["uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.patch.json"],
        )

    def test_resolve_upstream_patch_release_dual_and_legacy(self) -> None:
        # Dual upstream: v0.0.1 has only full .zip; sibling v0.0.1-patches has -patch.zip
        full_rel = br.UpstreamRelease(
            repo=br.DEFAULT_FW_REPO,
            tag="v0.0.1",
            asset_names=["uv5r-mini-nrfb-v0.05-open-ht-v0.0.1.zip", "uv5r-mini-nrfb-v0.05-open-ht-v0.0.1.ufw"],
        )
        patch_rel = br.UpstreamRelease(
            repo=br.DEFAULT_FW_REPO,
            tag="v0.0.1-patches",
            asset_names=["uv5r-mini-nrfb-v0.05-open-ht-v0.0.1-patch.zip"],
        )
        with mock.patch.object(br, "fetch_release_metadata", return_value=patch_rel) as mocked:
            got = br.resolve_upstream_patch_release(br.DEFAULT_FW_REPO, full_rel, "latest")
            self.assertEqual(got.tag, "v0.0.1-patches")
            mocked.assert_called_once_with(br.DEFAULT_FW_REPO, "v0.0.1-patches")

        # Legacy combined upstream: v0.0.1 already contains -patch.zip -> no extra fetch needed
        combined_rel = br.UpstreamRelease(
            repo=br.DEFAULT_FW_REPO,
            tag="v0.0.1",
            asset_names=[
                "uv5r-mini-nrfb-v0.05-open-ht-v0.0.1.zip",
                "uv5r-mini-nrfb-v0.05-open-ht-v0.0.1-patch.zip",
            ],
        )
        with mock.patch.object(br, "fetch_release_metadata") as mocked:
            got2 = br.resolve_upstream_patch_release(br.DEFAULT_FW_REPO, combined_rel, "latest")
            self.assertEqual(got2.tag, "v0.0.1")
            mocked.assert_not_called()

    def test_discover_local_patch_artifacts_filters_by_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            patches = dist / "patches"
            json_dir = patches / "json"
            json_dir.mkdir(parents=True)
            fw_zip = dist / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip"
            fw_zip.write_bytes(b"ZIP")

            want_patch = patches / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0-patch.zip"
            want_json = json_dir / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.patch.json"
            stale_patch = patches / "uv5r-mini-nrfb-v0.05-open-ht-v0.0.1-patch.zip"
            stale_json = json_dir / "uv5r-mini-nrfb-v0.05-open-ht-v0.0.1.patch.json"
            for p in (want_patch, want_json, stale_patch, stale_json):
                p.write_bytes(b"DATA")

            got_patch, got_extras = br.discover_local_patch_artifacts(fw_zip)
            self.assertEqual(got_patch, want_patch)
            self.assertEqual(got_extras, [want_json])

    def test_verify_sha256sums_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            good = d / "open-ht-tool-linux-amd64"
            good.write_bytes(b"hello tool")
            digest = hashlib.sha256(b"hello tool").hexdigest()
            sums = d / "SHA256SUMS"
            sums.write_text(f"{digest}  {good.name}\n", encoding="utf-8")

            self.assertEqual(br.verify_sha256sums(sums, d), [good.name])

            good.write_bytes(b"corrupted")
            with self.assertRaises(ValueError):
                br.verify_sha256sums(sums, d)

    def test_build_full_and_patch_platform_bundles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw_name = "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.ufw"
            fw_zip = root / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip"
            with zipfile.ZipFile(fw_zip, "w") as zf:
                zf.writestr("release.json", '{"version":"v0.2.0"}')
                zf.writestr(fw_name, b"UFWDATA")
                zf.writestr("logo/boot.png", b"PNGDATA")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n1 = "fm.app"\n')
                zf.writestr("apps/cw.app", b"CWAPP")
                zf.writestr("apps/fm.app", b"FMAPP")

            patch_zip = root / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0-patch.zip"
            with zipfile.ZipFile(patch_zip, "w") as zf:
                zf.writestr("release.json", '{"version":"v0.2.0"}')
                zf.writestr("uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.htp", b"HTP1")
                zf.writestr("patches/from-cw-v0.1.0-to-v0.2.0.htp", b"HTP1INC")
                zf.writestr("logo/boot.png", b"PNGDATA")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n1 = "fm.app"\n')
                zf.writestr("apps/cw.app", b"CWAPP")
                zf.writestr("apps/fm.app", b"FMAPP")

            json_file = root / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.patch.json"
            json_file.write_text("{}", encoding="utf-8")

            tool_dir = root / "tools"
            tool_dir.mkdir()
            tool_files = [
                ("open-ht-tool-windows-amd64.exe", b"WINCLI"),
                ("open-ht-tool-gui-windows-amd64.exe", b"WINGUI"),
                ("open-ht-tool-linux-amd64", b"LINCLI"),
                ("open-ht-tool-gui-linux-amd64", b"LINGUI"),
                ("open-ht-tool-linux-arm64", b"ARMCLI"),
                ("open-ht-tool-darwin-amd64", b"MACX64"),
                ("open-ht-tool-darwin-arm64", b"MACARM"),
            ]
            sum_lines = []
            for name, data in tool_files:
                (tool_dir / name).write_bytes(data)
                sum_lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
            (tool_dir / "SHA256SUMS").write_text("\n".join(sum_lines) + "\n", encoding="utf-8")

            # 1. Full release bundles (v0.1.0)
            full_payload = br.extract_and_validate_fw_zip(
                fw_zip, root / "fw_full_extract", patches_only=False
            )
            self.assertEqual(full_payload.primary_ufw, fw_name)
            self.assertFalse(full_payload.is_patch_only)

            dist = root / "dist"
            full_assets, full_manifest = br.build_platform_bundles(
                release_tag="v0.1.0",
                fw_payload=full_payload,
                tool_dir=tool_dir,
                dist_dir=dist,
                fw_tag="v0.2.0",
                tool_tag="v0.3.0",
            )
            self.assertEqual(len(full_assets), 6)  # 5 platform zips + SHA256SUMS
            lin_full = full_manifest["linux-x64-bf-uv-5r-mini-v0.1.0.zip"]
            self.assertIn(fw_name, lin_full)
            self.assertIn("apps/fm.app", lin_full)
            self.assertIn("open-ht-tool", lin_full)
            self.assertIn("GUI_open-ht-tool", lin_full)
            self.assertFalse(any(m.endswith(".htp") for m in lin_full))

            # 2. Patch release bundles (v0.1.0-patches)
            patch_payload = br.extract_and_validate_fw_zip(
                patch_zip,
                root / "fw_patch_extract",
                patches_only=True,
                include_source_patch_zip=True,
                extra_patch_files=[json_file],
            )
            self.assertTrue(patch_payload.is_patch_only)
            self.assertEqual(patch_payload.patch_zip_arcname, patch_zip.name)

            patch_dist = dist / "patches"
            patch_assets, patch_manifest = br.build_platform_bundles(
                release_tag="v0.1.0-patches",
                fw_payload=patch_payload,
                tool_dir=tool_dir,
                dist_dir=patch_dist,
                fw_tag="v0.2.0-patches",
                tool_tag="v0.3.0",
            )
            self.assertEqual(len(patch_assets), 6)
            lin_patch = patch_manifest["linux-x64-bf-uv-5r-mini-v0.1.0-patches.zip"]
            self.assertIn(patch_zip.name, lin_patch)
            self.assertIn("uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.htp", lin_patch)
            self.assertIn("patches/from-cw-v0.1.0-to-v0.2.0.htp", lin_patch)
            self.assertIn(json_file.name, lin_patch)
            self.assertIn("apps/fm.app", lin_patch)
            self.assertFalse(any(m.endswith(".ufw") for m in lin_patch))

            # Verify macOS .app.zip repackaging as GUI_open-ht-tool.app omits raw GUI binary
            (tool_dir / "open-ht-tool-gui-darwin-arm64").write_bytes(b"MACRAWGUI")
            mac_app_zip = tool_dir / "open-ht-tool-gui-darwin-arm64.app.zip"
            with zipfile.ZipFile(mac_app_zip, "w") as zf:
                zf.writestr("open-ht-tool.app/Contents/Info.plist", "<plist/>")
                zf.writestr("open-ht-tool.app/Contents/MacOS/open-ht-tool-gui", b"MACAPPBIN")
            _, mac_manifest = br.build_platform_bundles(
                release_tag="v0.1.0",
                fw_payload=full_payload,
                tool_dir=tool_dir,
                dist_dir=dist,
                fw_tag="v0.2.0",
                tool_tag="v0.3.0",
            )
            self.assertIn(
                "GUI_open-ht-tool.app/Contents/MacOS/open-ht-tool-gui",
                mac_manifest["mac-m1-bf-uv-5r-mini-v0.1.0.zip"],
            )
            self.assertNotIn("GUI_open-ht-tool", mac_manifest["mac-m1-bf-uv-5r-mini-v0.1.0.zip"])

            # Verify exec bits and QUICKSTART contents in both full and patch zips
            with zipfile.ZipFile(dist / "linux-x64-bf-uv-5r-mini-v0.1.0.zip", "r") as zf:
                self.assertEqual((zf.getinfo("open-ht-tool").external_attr >> 16) & 0o777, 0o755)
                self.assertEqual((zf.getinfo("GUI_open-ht-tool").external_attr >> 16) & 0o777, 0o755)
                self.assertEqual((zf.getinfo(fw_name).external_attr >> 16) & 0o777, 0o644)
                qs = zf.read("QUICKSTART.txt").decode("utf-8")
                self.assertIn("PTT-A (top PTT) + =", qs)
                self.assertIn("UPDATE...", qs)
                self.assertIn("Full Install", qs)
                self.assertIn(f"./open-ht-tool flash {fw_name}", qs)

            with zipfile.ZipFile(patch_dist / "linux-x64-bf-uv-5r-mini-v0.1.0-patches.zip", "r") as zf:
                pqs = zf.read("QUICKSTART.txt").decode("utf-8")
                self.assertIn("Patch Install Package v0.1.0-patches", pqs)
                self.assertIn(f"patch-flash {patch_zip.name}", pqs)
                self.assertIn("click Patch", pqs)

    def test_patches_only_copyright_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full_zip = root / "uv5r-mini-full.zip"
            with zipfile.ZipFile(full_zip, "w") as zf:
                zf.writestr("uv5r-mini.ufw", b"UFW")
                zf.writestr("logo/boot.png", b"PNG")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n')
                zf.writestr("apps/cw.app", b"CW")

            with self.assertRaisesRegex(ValueError, "Copyright guard"):
                br.extract_and_validate_fw_zip(full_zip, root / "bad_out", patches_only=True)

    def test_missing_app_in_fw_zip_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw_zip = root / "bad.zip"
            with zipfile.ZipFile(fw_zip, "w") as zf:
                zf.writestr("uv5r-mini.ufw", b"UFWDATA")
                zf.writestr("logo/boot.png", b"PNGDATA")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n')
            with self.assertRaises(FileNotFoundError):
                br.extract_and_validate_fw_zip(fw_zip, root / "out")

    def test_build_gh_release_cmd_latest_flags(self) -> None:
        notes = Path("/tmp/notes.md")
        assets = [Path("/tmp/a.zip")]
        full_cmd = br.build_gh_release_cmd(
            "v0.0.1", "title", notes, assets, repo=br.DEFAULT_RELEASE_REPO, draft=False, is_latest=True
        )
        self.assertIn("--latest", full_cmd)
        self.assertNotIn("--latest=false", full_cmd)

        patch_cmd = br.build_gh_release_cmd(
            "v0.0.1-patches", "title", notes, assets, repo=br.DEFAULT_RELEASE_REPO, draft=False, is_latest=False
        )
        self.assertIn("--latest=false", patch_cmd)
        self.assertNotIn("--latest", patch_cmd)

        draft_cmd = br.build_gh_release_cmd(
            "v0.0.1-patches", "title", notes, assets, repo=br.DEFAULT_RELEASE_REPO, draft=True, is_latest=False
        )
        self.assertIn("--draft", draft_cmd)
        self.assertNotIn("--latest", draft_cmd)
        self.assertNotIn("--latest=false", draft_cmd)

    def test_cli_dual_dry_run_and_tag_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw_zip = root / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip"
            with zipfile.ZipFile(fw_zip, "w") as zf:
                zf.writestr("uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.ufw", b"UFW")
                zf.writestr("logo/boot.png", b"PNG")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n')
                zf.writestr("apps/cw.app", b"CW")

            patches_dir = root / "patches"
            patches_dir.mkdir()
            patch_zip = patches_dir / "uv5r-mini-nrfb-v0.05-open-ht-v0.2.0-patch.zip"
            with zipfile.ZipFile(patch_zip, "w") as zf:
                zf.writestr("uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.htp", b"HTP1")
                zf.writestr("logo/boot.png", b"PNG")
                zf.writestr("apps/apps.toml", '[slots]\n0 = "cw.app"\n')
                zf.writestr("apps/cw.app", b"CW")

            tool_dir = root / "tools"
            tool_dir.mkdir()
            for target in br.PLATFORMS:
                (tool_dir / f"open-ht-tool-{target.upstream_id}{target.ext}").write_bytes(b"CLI")

            repo_root = Path(__file__).resolve().parent.parent
            res = subprocess.run(
                [
                    sys.executable,
                    str(repo_root / "scripts" / "bundle_release.py"),
                    "--tag",
                    "v0.0.1",
                    "--local-fw-zip",
                    str(fw_zip),
                    "--local-tool-dir",
                    str(tool_dir),
                    "--bundle-only",
                    "--dry-run",
                ],
                cwd=repo_root,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("dist/windows-bf-uv-5r-mini-v0.0.1.zip", res.stdout)
            self.assertIn("dist/mac-m1-bf-uv-5r-mini-v0.0.1.zip", res.stdout)
            self.assertIn("dist/patches/windows-bf-uv-5r-mini-v0.0.1-patches.zip", res.stdout)
            self.assertIn("dist/patches/mac-m1-bf-uv-5r-mini-v0.0.1-patches.zip", res.stdout)
            self.assertIn("dist/SHA256SUMS", res.stdout)
            self.assertIn("dist/patches/SHA256SUMS", res.stdout)

    def test_fetch_release_metadata_surfaces_clear_error(self) -> None:
        err = subprocess.CalledProcessError(1, ["gh"], stderr="no releases found")
        with mock.patch.object(br, "run_cmd", side_effect=err):
            with self.assertRaises(RuntimeError) as ctx:
                br.fetch_release_metadata("Fuzion-Software/bf-uv-5r-mini-firmware-open", "latest")
        self.assertIn("Fuzion-Software/bf-uv-5r-mini-firmware-open", str(ctx.exception))
        self.assertIn("no releases found", str(ctx.exception))

    def test_make_release_notes_full_and_patches(self) -> None:
        full_assets = [Path(t.zip_name("v0.1.0")) for t in br.PLATFORMS]
        notes = br.make_release_notes(
            tag="v0.1.0",
            fw_repo=br.DEFAULT_FW_REPO,
            fw_tag="v0.2.0",
            tool_repo=br.DEFAULT_TOOL_REPO,
            tool_tag="v0.0.8",
            assets=full_assets,
        )
        for expected in (
            "### Flashing Instructions",
            "install.command",
            "PTT-A (top PTT) + `=`",
            "UPDATE...",
            "Full Install",
            "Manage Channels",
            "windows-bf-uv-5r-mini-v0.1.0.zip",
            "mac-m1-bf-uv-5r-mini-v0.1.0.zip",
        ):
            self.assertIn(expected, notes)

        patch_assets = [Path(t.zip_name("v0.1.0-patches")) for t in br.PLATFORMS]
        patch_notes = br.make_release_notes(
            tag="v0.1.0-patches",
            fw_repo=br.DEFAULT_FW_REPO,
            fw_tag="v0.2.0-patches",
            tool_repo=br.DEFAULT_TOOL_REPO,
            tool_tag="v0.0.8",
            assets=patch_assets,
        )
        for expected in (
            "patch** release `v0.1.0-patches`",
            "Click Patch",
            "patch-flash",
            "BF_UV5RMINI_TAG=v0.1.0-patches",
            "windows-bf-uv-5r-mini-v0.1.0-patches.zip",
        ):
            self.assertIn(expected, patch_notes)


if __name__ == "__main__":
    unittest.main()
