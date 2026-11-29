#!/usr/bin/env python3
"""Download upstream UV-5R Mini firmware + open-ht-tool releases and package dual per-platform releases.

By default, every release produces TWO GitHub releases for a given semver `<tag>`:
  1. `<tag>` (marked Latest): per-platform zips containing the full `.ufw` image,
     10 OVL2 `.app`s, `logo/boot.png`, `open-ht-tool` CLI + GUI, and `QUICKSTART.txt`
     (plus `dist/SHA256SUMS`).
  2. `<tag>-patches` (`--latest=false`): copyright-clean per-platform patch zips
     containing `*-patch.zip`, `*.htp` (+ optional incremental `from-*.htp` / `.patch.json`),
     10 OVL2 `.app`s, `logo/boot.png`, `open-ht-tool` CLI + GUI, and patch `QUICKSTART.txt`
     (zero `.ufw`; plus `dist/patches/SHA256SUMS`).

Pass `--patches-only` to publish only `<tag>-patches` or `--full-only` to publish only `<tag>`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RELEASE_REPO = "Fuzion-Software/bf-uv-5r-mini"
DEFAULT_FW_REPO = "Fuzion-Software/bf-uv-5r-mini-firmware-open"
DEFAULT_TOOL_REPO = "Fuzion-Software/open-ht-tool"
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
GITHUB_REPO_RE = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")


@dataclass(frozen=True)
class PlatformTarget:
    upstream_id: str
    ext: str
    bundle_prefix: str
    label: str

    def zip_name(self, release_tag: str) -> str:
        return f"{self.bundle_prefix}-{release_tag}.zip"


PLATFORMS: tuple[PlatformTarget, ...] = (
    PlatformTarget("windows-amd64", ".exe", "windows-bf-uv-5r-mini", "Windows (64-bit)"),
    PlatformTarget("darwin-arm64", "", "mac-m1-bf-uv-5r-mini", "Mac Apple Silicon (M1/M2/M3/M4)"),
    PlatformTarget("darwin-amd64", "", "mac-intel-bf-uv-5r-mini", "Mac Intel"),
    PlatformTarget("linux-amd64", "", "linux-x64-bf-uv-5r-mini", "Linux x64"),
    PlatformTarget("linux-arm64", "", "linux-arm64-bf-uv-5r-mini", "Linux ARM64"),
)


@dataclass(frozen=True)
class UpstreamRelease:
    repo: str
    tag: str
    asset_names: list[str]


@dataclass(frozen=True)
class FirmwarePayload:
    entries: list[tuple[Path, str]]
    primary_ufw: str | None
    primary_htp: str | None
    patch_zip_arcname: str | None

    @property
    def is_patch_only(self) -> bool:
        return self.primary_ufw is None


def run_cmd(
    cmd: list[str],
    capture: bool = False,
    check: bool = True,
    use_upstream_token: bool = False,
) -> str:
    env = os.environ.copy()
    if use_upstream_token and env.get("UPSTREAM_TOKEN"):
        env["GH_TOKEN"] = env["UPSTREAM_TOKEN"]
    elif "GH_TOKEN" not in env and env.get("UPSTREAM_TOKEN"):
        env["GH_TOKEN"] = env["UPSTREAM_TOKEN"]
    res = subprocess.run(
        cmd,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=capture,
        check=check,
    )
    return res.stdout.strip() if capture else ""


def parse_semver(tag: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.match(tag.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def resolve_github_repo(remote: str = "origin") -> str | None:
    url = run_cmd(["git", "remote", "get-url", remote], capture=True, check=False)
    if not url:
        return None
    m = GITHUB_REPO_RE.search(url.strip())
    return m.group(1) if m else None


def latest_semver_tag(repo: str | None = None) -> str | None:
    candidates: list[tuple[tuple[int, int, int], str]] = []

    gh_cmd = ["gh", "release", "list", "--limit", "50", "--json", "tagName"]
    if repo:
        gh_cmd.extend(["--repo", repo])
    res = subprocess.run(
        gh_cmd,
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if res.returncode == 0 and res.stdout.strip():
        for item in json.loads(res.stdout):
            tag = item.get("tagName", "")
            parsed = parse_semver(tag)
            if parsed is not None:
                candidates.append((parsed, f"v{parsed[0]}.{parsed[1]}.{parsed[2]}"))

    tag_out = run_cmd(["git", "tag", "-l"], capture=True, check=False)
    for line in tag_out.splitlines():
        parsed = parse_semver(line)
        if parsed is not None:
            candidates.append((parsed, f"v{parsed[0]}.{parsed[1]}.{parsed[2]}"))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def bump_semver(base_tag: str | None, level: str) -> str:
    if base_tag is None:
        major, minor, micro = 0, 0, 0
    else:
        parsed = parse_semver(base_tag)
        if parsed is None:
            raise ValueError(f"Latest tag {base_tag!r} is not valid semver")
        major, minor, micro = parsed

    if level == "major":
        return f"v{major + 1}.0.0"
    if level == "minor":
        return f"v{major}.{minor + 1}.0"
    if level == "micro":
        return f"v{major}.{minor}.{micro + 1}"
    raise ValueError(f"Unknown bump level: {level}")


def tag_or_release_exists(tag: str, repo: str | None = None) -> bool:
    local = run_cmd(["git", "tag", "-l", tag], capture=True, check=False)
    if local == tag:
        return True
    gh_cmd = ["gh", "release", "view", tag]
    if repo:
        gh_cmd.extend(["--repo", repo])
    gh_res = subprocess.run(
        gh_cmd,
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    return gh_res.returncode == 0


def fetch_release_metadata(repo: str, requested_tag: str) -> UpstreamRelease:
    cmd = ["gh", "release", "view"]
    if requested_tag != "latest":
        cmd.append(requested_tag)
    cmd.extend(["--repo", repo, "--json", "tagName,assets"])
    try:
        raw = run_cmd(cmd, capture=True, use_upstream_token=True)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        suffix = f" ({detail})" if detail else ""
        raise RuntimeError(
            f"Could not fetch release {requested_tag!r} from {repo}; "
            f"ensure a published release exists there{suffix}"
        ) from e
    data = json.loads(raw)
    tag = data["tagName"]
    names = [a["name"] for a in data.get("assets", []) if isinstance(a.get("name"), str)]
    return UpstreamRelease(repo=repo, tag=tag, asset_names=names)


def download_release_patterns(
    repo: str, tag: str, dest_dir: Path, patterns: list[str]
) -> None:
    cmd = ["gh", "release", "download", tag, "--repo", repo, "--dir", str(dest_dir)]
    for pat in patterns:
        cmd.extend(["--pattern", pat])
    run_cmd(cmd, use_upstream_token=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def verify_sha256sums(sums_path: Path, files_dir: Path) -> list[str]:
    expected: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS line in {sums_path}: {line!r}")
        digest = parts[0].lower()
        name = parts[1].lstrip("*").strip()
        expected[name] = digest

    verified: list[str] = []
    for path in sorted(files_dir.iterdir()):
        if not path.is_file() or path.name == sums_path.name:
            continue
        if path.name not in expected:
            continue
        actual = sha256_file(path)
        if actual != expected[path.name]:
            raise ValueError(
                f"SHA-256 mismatch for {path.name}: got {actual}, expected {expected[path.name]}"
            )
        verified.append(path.name)
    return verified


def parse_manifest_apps(apps_toml: Path) -> list[str]:
    data = tomllib.loads(apps_toml.read_text(encoding="utf-8"))
    slots = data.get("slots", {})
    if not isinstance(slots, dict) or not slots:
        raise ValueError(f"No [slots] entries found in {apps_toml}")

    files: list[str] = []
    seen: set[str] = set()
    for _, raw_name in sorted(slots.items(), key=lambda kv: int(kv[0])):
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError(f"Invalid app entry {raw_name!r} in {apps_toml}")
        clean = raw_name.strip()
        if Path(clean).name != clean or not clean.endswith(".app"):
            raise ValueError(f"Expected plain .app filename in {apps_toml}, got {raw_name!r}")
        if clean not in seen:
            seen.add(clean)
            files.append(clean)
    return files


def find_fw_bundle_name(asset_names: list[str], patches_only: bool = False) -> str:
    """Locate the UV-5R Mini firmware release zip (full zip by default, or -patch.zip when patches_only=True)."""
    zips = sorted(n for n in asset_names if n.startswith("uv5r-mini-") and n.endswith(".zip"))
    patch_zips = [n for n in zips if n.endswith("-patch.zip")]
    full_zips = [n for n in zips if not n.endswith("-patch.zip")]

    if patches_only:
        if patch_zips:
            return patch_zips[0]
        raise FileNotFoundError(
            f"No uv5r-mini-*-patch.zip bundle found in upstream assets: {asset_names}"
        )

    if full_zips:
        return full_zips[0]
    raise FileNotFoundError(
        f"No full uv5r-mini-*.zip release bundle found in upstream assets: {asset_names}"
    )


def find_patch_json_assets(asset_names: list[str]) -> list[str]:
    """Return upstream `.patch.json` assets for inclusion in the `-patches` release."""
    return sorted(n for n in asset_names if n.endswith(".patch.json"))


def resolve_upstream_patch_release(
    fw_repo: str,
    fw_rel: UpstreamRelease | None,
    requested_fw_tag: str,
    explicit_patch_tag: str | None = None,
) -> UpstreamRelease:
    """Resolve the upstream release containing `uv5r-mini-*-patch.zip`.

    Supports both:
      - Dual upstream releases (`vX.Y.Z` for full + `vX.Y.Z-patches` for patches), and
      - Legacy combined upstream releases (where `vX.Y.Z` itself contains `*-patch.zip`).
    """
    if explicit_patch_tag:
        return fetch_release_metadata(fw_repo, explicit_patch_tag)

    base_rel = fw_rel
    if base_rel is None:
        base_rel = fetch_release_metadata(fw_repo, requested_fw_tag)

    # Legacy single combined upstream release fallback
    if any(n.startswith("uv5r-mini-") and n.endswith("-patch.zip") for n in base_rel.asset_names):
        return base_rel

    sibling_tag = (
        base_rel.tag if base_rel.tag.endswith("-patches") else f"{base_rel.tag}-patches"
    )
    return fetch_release_metadata(fw_repo, sibling_tag)


def extract_and_validate_fw_zip(
    fw_zip: Path,
    out_dir: Path,
    *,
    patches_only: bool = False,
    include_source_patch_zip: bool = False,
    extra_patch_files: list[Path] | None = None,
) -> FirmwarePayload:
    """Extract a UV-5R Mini firmware zip safely and return validated archive entries."""
    with zipfile.ZipFile(fw_zip, "r") as zf:
        for info in zf.infolist():
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe path in firmware archive {fw_zip}: {info.filename!r}")
        zf.extractall(out_dir)

    boot_logo = out_dir / "logo" / "boot.png"
    apps_toml = out_dir / "apps" / "apps.toml"
    for required in (boot_logo, apps_toml):
        if not required.is_file():
            raise FileNotFoundError(
                f"Firmware bundle {fw_zip} missing required file: {required.relative_to(out_dir)}"
            )

    root_ufws = sorted(p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() == ".ufw")
    root_htps = sorted(p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() == ".htp")

    if patches_only and root_ufws:
        raise ValueError(
            f"Copyright guard: {fw_zip.name} contains full .ufw ({root_ufws[0].name}) "
            f"but --patches-only was requested"
        )
    if not patches_only and not root_ufws:
        raise FileNotFoundError(
            f"Full firmware bundle {fw_zip} is missing a .ufw firmware image"
        )
    if patches_only and not root_htps:
        raise FileNotFoundError(
            f"Patch firmware bundle {fw_zip} is missing a .htp patch file"
        )

    entries: list[tuple[Path, str]] = []
    seen_arcs: set[str] = set()

    def add_entry(src: Path, arcname: str) -> None:
        if arcname not in seen_arcs:
            seen_arcs.add(arcname)
            entries.append((src, arcname))

    primary_ufw: str | None = None
    primary_htp: str | None = None
    patch_zip_arcname: str | None = None

    if not patches_only:
        for ufw in root_ufws:
            if primary_ufw is None:
                primary_ufw = ufw.name
            add_entry(ufw, ufw.name)
    else:
        if include_source_patch_zip and fw_zip.is_file():
            patch_zip_arcname = fw_zip.name
            add_entry(fw_zip, fw_zip.name)
        for htp in root_htps:
            if primary_htp is None:
                primary_htp = htp.name
            add_entry(htp, htp.name)
        extracted_patches = out_dir / "patches"
        if extracted_patches.is_dir():
            for p in sorted(extracted_patches.rglob("*")):
                if p.is_file():
                    if p.suffix.lower() == ".ufw":
                        raise ValueError(f"Copyright guard: {fw_zip.name} contains nested .ufw")
                    rel = p.relative_to(out_dir).as_posix()
                    add_entry(p, rel)
        for extra in sorted(extra_patch_files or [], key=lambda p: p.name):
            if not extra.is_file() or extra.suffix.lower() == ".ufw":
                continue
            add_entry(extra, extra.name)

    release_json = out_dir / "release.json"
    if release_json.is_file():
        add_entry(release_json, "release.json")

    add_entry(boot_logo, "logo/boot.png")
    add_entry(apps_toml, "apps/apps.toml")
    for app_name in parse_manifest_apps(apps_toml):
        app_path = out_dir / "apps" / app_name
        if not app_path.is_file():
            raise FileNotFoundError(
                f"Firmware bundle {fw_zip} missing manifest app apps/{app_name}"
            )
        add_entry(app_path, f"apps/{app_name}")

    return FirmwarePayload(
        entries=entries,
        primary_ufw=primary_ufw,
        primary_htp=primary_htp,
        patch_zip_arcname=patch_zip_arcname,
    )


def make_quickstart_text(
    target: PlatformTarget,
    cli_name: str,
    gui_name: str | None,
    release_tag: str,
    fw_tag: str,
    tool_tag: str,
    fw_payload: FirmwarePayload,
) -> str:
    prefix = "" if target.ext == ".exe" else "./"
    if target.upstream_id.startswith("darwin-"):
        os_note = (
            "First time on Mac (if macOS blocks opening the downloaded tool):\n"
            "  Open Terminal in this folder and run:\n"
            "    xattr -cr .\n"
            "  (Or Right-click -> Open, then click Open Anyway in System Settings -> Privacy & Security.)\n\n"
        )
    elif target.upstream_id.startswith("windows-"):
        os_note = (
            "First time on Windows (if Windows SmartScreen prompts):\n"
            "  Click 'More info' -> 'Run anyway'.\n\n"
        )
    else:
        os_note = ""

    if fw_payload.is_patch_only:
        patch_target = fw_payload.patch_zip_arcname or fw_payload.primary_htp or "uv5r-mini-patch.zip"
        pkg_title = f"Baofeng UV-5R Mini Patch Install Package {release_tag} ({target.label})"
        folder_desc = f"{patch_target}, apps/, and logo/boot.png"
        gui_action = (
            f"7. Select Baofeng UV-5R Mini as the radio model and click Patch, then choose {patch_target}.\n"
            f"   Follow the prompt to read your stock flash, re-enter UPDATE... mode, and flash the patched firmware\n"
            f"   (selecting {patch_target} also auto-installs all 10 overlay apps and the boot logo).\n"
            f"8. Individual steps (optional): After rebooting normally, you can also run 2. Install All Apps or\n"
            f"   3. Update Boot Logo at any time (apps/ and logo/boot.png are auto-detected next to the tool).\n"
        )
        cli_flash_block = (
            f"1. Put the radio into UPDATE... mode (hold PTT-A + = while turning Power ON), then patch-flash:\n"
            f"   {prefix}{cli_name} patch-flash {patch_target}\n\n"
            f"2. Turn the radio ON normally to the standby screen to re-install all 10 apps + boot logo if needed:\n"
            f"   {prefix}{cli_name} install-all --radio uv-5r-mini --apps-dir apps\n"
        )
    else:
        fw_file = fw_payload.primary_ufw or "uv5r-mini-nrfb-v0.05-open-ht.ufw"
        pkg_title = f"Baofeng UV-5R Mini Complete Install Package {release_tag} ({target.label})"
        folder_desc = f"{fw_file}, apps/, and logo/boot.png"
        gui_action = (
            f"7. Click Full Install to flash the firmware ({fw_file}), install all 10 overlay apps, and update the boot logo.\n"
            f"8. Each step can also be done individually (1. Flash Firmware, 2. Install All Apps, 3. Update Boot Logo).\n"
        )
        cli_flash_block = (
            f"1. Plug the radio in and put it into UPDATE... mode (hold PTT-A + = while turning Power ON), then run:\n"
            f"   {prefix}{cli_name} flash {fw_file}\n\n"
            f"2. Turn the radio ON normally to the standby screen, then install all 10 overlay apps + boot logo:\n"
            f"   {prefix}{cli_name} install-all --radio uv-5r-mini --apps-dir apps\n"
        )

    gui_section = (
        f"Flashing Instructions (GUI — Recommended):\n"
        f"1. Download and extract the release (already done if you are reading this file).\n"
        f"2. Navigate to this extracted release folder (containing {folder_desc}).\n"
        f"3. Plug the radio into your computer using the K1 USB programming cable.\n"
        f"4. Put the radio in UPDATE... mode: hold PTT-A (top PTT) + = while turning the radio ON.\n"
        f"   The screen will display UPDATE...\n"
        f"5. Open the GUI app: {gui_name}\n"
        f"6. Select Baofeng UV-5R Mini and verify/select your USB port (click Detect Radio if needed).\n"
        f"   If the radio cannot be detected, check the K1 cable seating (push firmly!), USB port/driver,\n"
        f"   and confirm the radio shows UPDATE... on screen.\n"
        f"{gui_action}"
        f"9. Use Manage Channels to program channels in the radio. It is designed to work with this firmware,\n"
        f"   so there is no need to use separate software such as CHIRP at the moment.\n\n"
        if gui_name
        else ""
    )
    cli_step = (
        "Alternative — Terminal / Command Line"
        if gui_name
        else "Flashing Instructions (Command Line)"
    )

    return (
        f"{pkg_title}\n"
        f"Firmware: {DEFAULT_FW_REPO} ({fw_tag})\n"
        f"Tool:     {DEFAULT_TOOL_REPO} ({tool_tag})\n\n"
        f"{os_note}"
        f"{gui_section}"
        f"{cli_step}:\n"
        f"{cli_flash_block}"
    )


def write_zip_entry(
    zf: zipfile.ZipFile,
    src: Path | None,
    arcname: str,
    executable: bool = False,
    text: str | None = None,
) -> None:
    zi = zipfile.ZipInfo(arcname)
    zi.create_system = 3
    zi.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o100755 if executable else 0o100644
    zi.external_attr = mode << 16
    if text is not None:
        zi.date_time = time.localtime()[:6]
        zf.writestr(zi, text.encode("utf-8"))
    elif src is not None:
        zi.date_time = zipfile.ZipInfo.from_file(src, arcname).date_time
        zf.writestr(zi, src.read_bytes())
    else:
        raise ValueError("write_zip_entry requires src or text")


def build_platform_bundles(
    release_tag: str,
    fw_payload: FirmwarePayload,
    tool_dir: Path,
    dist_dir: Path,
    fw_tag: str,
    tool_tag: str,
    verify_tool_sums: bool = True,
) -> tuple[list[Path], dict[str, list[str]]]:
    sums_path = tool_dir / "SHA256SUMS"
    if verify_tool_sums and sums_path.is_file():
        verify_sha256sums(sums_path, tool_dir)

    dist_dir.mkdir(parents=True, exist_ok=True)
    bundles: list[Path] = []
    manifest: dict[str, list[str]] = {}

    for target in PLATFORMS:
        src_cli_name = f"open-ht-tool-{target.upstream_id}{target.ext}"
        cli_path = tool_dir / src_cli_name
        if not cli_path.is_file():
            raise FileNotFoundError(f"Missing CLI binary in {tool_dir}: {src_cli_name}")

        src_mac_app_zip = tool_dir / f"open-ht-tool-gui-{target.upstream_id}.app.zip"
        has_mac_app = target.upstream_id.startswith("darwin-") and src_mac_app_zip.is_file()

        src_gui_name = f"open-ht-tool-gui-{target.upstream_id}{target.ext}"
        gui_path = tool_dir / src_gui_name
        has_gui = gui_path.is_file() and not has_mac_app

        zip_cli_name = f"open-ht-tool{target.ext}"
        zip_gui_name = f"GUI_open-ht-tool{target.ext}"

        zip_path = dist_dir / target.zip_name(release_tag)
        included: list[str] = []

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src_path, arcname in fw_payload.entries:
                write_zip_entry(zf, src_path, arcname, executable=False)
                included.append(arcname)

            is_unix = target.ext != ".exe"
            write_zip_entry(zf, cli_path, zip_cli_name, executable=is_unix)
            included.append(zip_cli_name)

            if has_gui:
                write_zip_entry(zf, gui_path, zip_gui_name, executable=is_unix)
                included.append(zip_gui_name)

            if has_mac_app:
                with zipfile.ZipFile(src_mac_app_zip, "r") as app_zf:
                    for info in app_zf.infolist():
                        if info.is_dir():
                            continue
                        parts = Path(info.filename).parts
                        if not parts or not parts[0].endswith(".app"):
                            continue
                        rel_inside = Path(*parts[1:])
                        arcname = (Path("GUI_open-ht-tool.app") / rel_inside).as_posix()
                        zi = zipfile.ZipInfo(arcname)
                        zi.create_system = 3
                        zi.compress_type = zipfile.ZIP_DEFLATED
                        zi.date_time = info.date_time
                        is_exec = "/Contents/MacOS/" in f"/{arcname}" or bool(
                            (info.external_attr >> 16) & 0o111
                        )
                        mode = 0o100755 if is_exec else 0o100644
                        zi.external_attr = mode << 16
                        zf.writestr(zi, app_zf.read(info.filename))
                        included.append(arcname)

            gui_label = (
                "GUI_open-ht-tool.app"
                if has_mac_app
                else (zip_gui_name if has_gui else None)
            )
            quickstart = make_quickstart_text(
                target=target,
                cli_name=zip_cli_name,
                gui_name=gui_label,
                release_tag=release_tag,
                fw_tag=fw_tag,
                tool_tag=tool_tag,
                fw_payload=fw_payload,
            )
            write_zip_entry(zf, None, "QUICKSTART.txt", executable=False, text=quickstart)
            included.append("QUICKSTART.txt")

        bundles.append(zip_path)
        manifest[zip_path.name] = included

    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in bundles]
    sums_out = dist_dir / "SHA256SUMS"
    sums_out.write_text("\n".join(sha_lines) + "\n", encoding="utf-8")
    return [*bundles, sums_out], manifest


def resolve_release_tag(target: str, repo: str | None = None) -> str:
    clean = target.strip()
    if clean in ("auto", "micro", "minor", "major"):
        level = "micro" if clean == "auto" else clean
        latest = latest_semver_tag(repo)
        tag = bump_semver(latest, level)
        print(f"Latest release/tag: {latest or '(none)'} -> bumping {level} to {tag}")
        return tag
    parsed = parse_semver(clean)
    if parsed is None:
        raise ValueError(
            f"{target!r} must be 'auto', 'micro', 'minor', 'major', or a semver like v1.2.3"
        )
    return f"v{parsed[0]}.{parsed[1]}.{parsed[2]}"


def build_gh_release_cmd(
    release_tag: str,
    title: str,
    notes_file: Path,
    assets: list[Path],
    *,
    repo: str | None,
    draft: bool,
    is_latest: bool,
) -> list[str]:
    cmd = [
        "gh",
        "release",
        "create",
        release_tag,
        "--title",
        title,
        "--notes-file",
        str(notes_file),
    ]
    if repo:
        cmd.extend(["--repo", repo])
    if draft:
        cmd.append("--draft")
    else:
        cmd.append("--latest" if is_latest else "--latest=false")
    cmd.extend(str(a) for a in assets)
    return cmd


def make_release_notes(
    tag: str,
    fw_repo: str,
    fw_tag: str,
    tool_repo: str,
    tool_tag: str,
    assets: list[Path],
    fw_payload: FirmwarePayload | None = None,
    release_repo: str = DEFAULT_RELEASE_REPO,
) -> str:
    raw_base = f"https://raw.githubusercontent.com/{release_repo}/main"
    is_patches = bool(fw_payload and fw_payload.is_patch_only) or tag.endswith("-patches")

    if is_patches:
        patch_ref = (
            (fw_payload.patch_zip_arcname or fw_payload.primary_htp)
            if fw_payload
            else "uv5r-mini-nrfb-v0.05-open-ht-<version>-patch.zip"
        )
        header = f"Combined Baofeng UV-5R Mini (NRFB V0.05) **patch** release `{tag}` (copyright-clean delta patches; contains no Baofeng stock `.ufw`)."
        fw_desc = f"`{patch_ref}`, `*.htp`, `apps/`, `logo/boot.png`"
        step7 = f"7. **Click Patch** and select `{patch_ref}` to read your radio's current flash, apply the delta patch in RAM, re-enter `UPDATE...` mode, and flash (+ auto-install all 10 overlay apps and boot logo)."
        cli_line = f"- `UPDATE...` mode (`PTT-A + =` + Power ON): `./open-ht-tool patch-flash {patch_ref}` (`open-ht-tool.exe` on Windows)"
        tag_env_note = f"\n       *(For this patches release, set `BF_UV5RMINI_TAG={tag}` before running the installer script.)*"
    else:
        fw_ref = (
            fw_payload.primary_ufw
            if fw_payload and fw_payload.primary_ufw
            else "uv5r-mini-nrfb-v0.05-open-ht-<version>.ufw"
        )
        header = f"Combined Baofeng UV-5R Mini (NRFB V0.05) release `{tag}`."
        fw_desc = f"`{fw_ref}`, `apps/`, `logo/boot.png`"
        step7 = "7. **Click Full Install** to flash the firmware, install all 10 overlay apps (including CW and FM Radio), and update the boot logo."
        cli_line = f"- `UPDATE...` mode (`PTT-A + =` + Power ON): `./open-ht-tool flash {fw_ref}` (`open-ht-tool.exe` on Windows)"
        tag_env_note = ""

    lines = [
        header,
        "",
        "### Upstream Releases",
        f"- **Firmware:** `{fw_repo}` @ `{fw_tag}` ({fw_desc})",
        f"- **Flashing Tool:** `{tool_repo}` @ `{tool_tag}` (`open-ht-tool` CLI + available GUI)",
        "",
        "### Flashing Instructions",
        "",
        "1. **Download the release**",
        f"   - **Installer script (recommended — bypasses browser quarantine):**{tag_env_note}",
        "     - **macOS:**",
        "       ```sh",
        f"       curl -fsSL -O {raw_base}/install.command",
        "       chmod +x install.command",
        "       ./install.command",
        "       ```",
        "     - **Linux:**",
        "       ```sh",
        f"       curl -fsSL -O {raw_base}/install.sh",
        "       chmod +x install.sh",
        "       ./install.sh",
        "       ```",
        "     - **Windows (Command Prompt):**",
        "       ```bat",
        f"       curl.exe -fsSL -o install.bat {raw_base}/install.bat",
        "       install.bat",
        "       ```",
        f"       *(Or in PowerShell: `Invoke-WebRequest -Uri {raw_base}/install.bat -OutFile install.bat; .\\install.bat`)*",
        "   - **Direct zip download:** Download and extract the zip for your computer from **Downloads** below (`mac-m1-bf-uv-5r-mini-...` for Apple Silicon Macs, `mac-intel-bf-uv-5r-mini-...` for Intel Macs, `windows-bf-uv-5r-mini-...` for Windows). On macOS, if downloaded via a browser, clear quarantine first: `xattr -cr /path/to/extracted-folder`.",
        "2. **Navigate to the folder** where the release was installed or extracted.",
        "3. **Plug the radio in** using your K1 USB programming cable.",
        "4. **Put the radio in UPDATE mode:** hold **PTT-A (top PTT) + `=`** while turning the radio **ON** (screen shows `UPDATE...`).",
        "5. **Open the GUI app** (`GUI_open-ht-tool.app` on macOS, `GUI_open-ht-tool.exe` on Windows, `GUI_open-ht-tool` on Linux).",
        "6. **Verify or select the radio/USB port:** Select **Baofeng UV-5R Mini** and verify the USB port (click **Detect Radio** if needed). If it still cannot be detected, check the K1 cable connection, USB driver, and confirm `UPDATE...` is on screen.",
        step7,
        "8. **Individual steps (optional):** Each step can also be done individually (**1. Flash Firmware**, **2. Install All Apps**, or **3. Update Boot Logo**).",
        "9. **Manage Channels:** Use **Manage Channels** to program channels in the radio. It is designed to work with this firmware so that there is no need to use separate software such as CHIRP at the moment.",
        "",
        "#### Alternative — Command Line (CLI)",
        cli_line,
        "- Normal standby mode: `./open-ht-tool install-all --radio uv-5r-mini --apps-dir apps`",
        "",
        "### Downloads",
    ]
    by_name = {a.name: a for a in assets}
    for target in PLATFORMS:
        name = target.zip_name(tag)
        if name in by_name:
            lines.append(f"- `{name}` — {target.label}")
    return "\n".join(lines) + "\n"


def discover_local_patch_artifacts(fw_zip: Path) -> tuple[Path | None, list[Path]]:
    """Locate the matching local `*-patch.zip` and optional `.patch.json` for a local firmware zip."""
    if fw_zip.name.endswith("-patch.zip"):
        stem = fw_zip.name[: -len("-patch.zip")]
        json_cand = fw_zip.parent / "json" / f"{stem}.patch.json"
        return fw_zip, ([json_cand] if json_cand.is_file() else [])

    patches_dir = fw_zip.parent / "patches"
    if not patches_dir.is_dir():
        return None, []

    stem = fw_zip.stem
    patch_zip = patches_dir / f"{stem}-patch.zip"
    if not patch_zip.is_file():
        return None, []
    json_cand = patches_dir / "json" / f"{stem}.patch.json"
    return patch_zip, ([json_cand] if json_cand.is_file() else [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Bundle upstream bf-uv-5r-mini-firmware-open and open-ht-tool into dual <tag> + <tag>-patches releases."
    )
    ap.add_argument(
        "target",
        nargs="?",
        default="micro",
        help="Explicit semver (vX.Y.Z) or bump level: auto, micro (default), minor, major",
    )
    ap.add_argument(
        "--tag",
        default=None,
        help="Explicit release tag (alias for passing a semver as the positional target, e.g. --tag v0.0.1)",
    )
    ap.add_argument("--fw-repo", default=DEFAULT_FW_REPO)
    ap.add_argument("--fw-tag", default="latest", help="Upstream full firmware release tag or 'latest'")
    ap.add_argument(
        "--fw-patch-tag",
        default=None,
        help="Upstream patch firmware release tag (defaults to <fw_tag>-patches or same release if combined)",
    )
    ap.add_argument("--tool-repo", default=DEFAULT_TOOL_REPO)
    ap.add_argument("--tool-tag", default="latest", help="Upstream open-ht-tool release tag or 'latest'")
    ap.add_argument(
        "--local-fw-zip",
        type=Path,
        help="Use a local full uv5r-mini-*.zip (or *-patch.zip with --patches-only) instead of downloading",
    )
    ap.add_argument(
        "--local-patch-zip",
        type=Path,
        help="Use a local uv5r-mini-*-patch.zip instead of auto-discovering next to --local-fw-zip",
    )
    ap.add_argument(
        "--local-tool-dir",
        type=Path,
        help="Use a local directory of open-ht-tool-* binaries",
    )
    ap.add_argument(
        "--patches-only",
        action="store_true",
        help="Build/publish only the <tag>-patches release (omits full <tag> release)",
    )
    ap.add_argument(
        "--full-only",
        action="store_true",
        help="Build/publish only the <tag> full release (omits <tag>-patches release)",
    )
    ap.add_argument(
        "--skip-tool-checksums",
        action="store_true",
        help="Skip verifying tool_dir/SHA256SUMS (useful with locally rebuilt open-ht-tool binaries)",
    )
    ap.add_argument(
        "--bundle-only",
        action="store_true",
        help="Write dist/*.zip and dist/patches/*.zip + SHA256SUMS without creating GitHub releases",
    )
    ap.add_argument("--draft", action="store_true", help="Create GitHub releases as drafts")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve tags and print planned bundles without modifying dist/ or publishing",
    )
    ap.add_argument(
        "--repo",
        default=None,
        help="Target GitHub repository (owner/name); defaults to git remote 'origin'",
    )
    args = ap.parse_args(argv)

    if args.patches_only and args.full_only:
        print("error: --patches-only and --full-only cannot both be set", file=sys.stderr)
        return 2

    publish_full = not args.patches_only
    publish_patches = not args.full_only
    repo = args.repo or resolve_github_repo("origin")
    raw_target = args.tag if args.tag is not None else args.target

    try:
        tag = resolve_release_tag(raw_target, repo)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    patch_tag = f"{tag}-patches"

    if not args.bundle_only and not args.dry_run:
        if publish_full and tag_or_release_exists(tag, repo):
            print(f"error: tag or GitHub release {tag!r} already exists", file=sys.stderr)
            return 1
        if publish_patches and tag_or_release_exists(patch_tag, repo):
            print(f"error: tag or GitHub release {patch_tag!r} already exists", file=sys.stderr)
            return 1

    try:
        fw_rel: UpstreamRelease | None = None
        fw_patch_rel: UpstreamRelease | None = None
        fw_tag = args.fw_tag
        fw_patch_tag = args.fw_patch_tag or (
            f"{args.fw_tag}-patches" if args.fw_tag != "latest" else "latest-patches"
        )
        full_bundle_name: str | None = None
        patch_bundle_name: str | None = None
        local_patch_zip: Path | None = None
        local_extra_patches: list[Path] = []

        if args.local_fw_zip is not None or args.local_patch_zip is not None:
            fw_tag = args.fw_tag if args.fw_tag != "latest" else "local"
            fw_patch_tag = args.fw_patch_tag or f"{fw_tag}-patches"
            if publish_full:
                if args.local_fw_zip is None:
                    raise FileNotFoundError("--local-fw-zip is required when publishing full local bundles")
                full_bundle_name = args.local_fw_zip.name
            if publish_patches:
                if args.local_patch_zip is not None:
                    local_patch_zip = args.local_patch_zip.resolve()
                    _, local_extra_patches = discover_local_patch_artifacts(local_patch_zip)
                elif args.local_fw_zip is not None:
                    local_patch_zip, local_extra_patches = discover_local_patch_artifacts(
                        args.local_fw_zip.resolve()
                    )
                if local_patch_zip is None:
                    raise FileNotFoundError(
                        "Could not locate local *-patch.zip; pass --local-patch-zip or build dist/patches/*-patch.zip"
                    )
                patch_bundle_name = local_patch_zip.name
        elif args.dry_run:
            if publish_full:
                try:
                    fw_rel = fetch_release_metadata(args.fw_repo, args.fw_tag)
                    fw_tag = fw_rel.tag
                    full_bundle_name = find_fw_bundle_name(fw_rel.asset_names, patches_only=False)
                except (subprocess.CalledProcessError, RuntimeError, FileNotFoundError):
                    fw_tag = args.fw_tag
                    full_bundle_name = "uv5r-mini-nrfb-v0.05-open-ht-<tag>.zip"
            if publish_patches:
                try:
                    fw_patch_rel = resolve_upstream_patch_release(
                        args.fw_repo, fw_rel, args.fw_tag, args.fw_patch_tag
                    )
                    fw_patch_tag = fw_patch_rel.tag
                    patch_bundle_name = find_fw_bundle_name(
                        fw_patch_rel.asset_names, patches_only=True
                    )
                except (subprocess.CalledProcessError, RuntimeError, FileNotFoundError):
                    fw_patch_tag = args.fw_patch_tag or (
                        f"{fw_tag}-patches" if fw_tag != "latest" else "<fw_tag>-patches"
                    )
                    patch_bundle_name = "uv5r-mini-nrfb-v0.05-open-ht-<tag>-patch.zip"
        else:
            if publish_full:
                fw_rel = fetch_release_metadata(args.fw_repo, args.fw_tag)
                fw_tag = fw_rel.tag
                full_bundle_name = find_fw_bundle_name(fw_rel.asset_names, patches_only=False)
            if publish_patches:
                fw_patch_rel = resolve_upstream_patch_release(
                    args.fw_repo, fw_rel, args.fw_tag, args.fw_patch_tag
                )
                fw_patch_tag = fw_patch_rel.tag
                patch_bundle_name = find_fw_bundle_name(
                    fw_patch_rel.asset_names, patches_only=True
                )

        if args.local_tool_dir is not None:
            tool_tag = args.tool_tag if args.tool_tag != "latest" else "local"
        elif args.dry_run:
            try:
                tool_rel = fetch_release_metadata(args.tool_repo, args.tool_tag)
                tool_tag = tool_rel.tag
            except (subprocess.CalledProcessError, RuntimeError):
                tool_tag = args.tool_tag
        else:
            tool_rel = fetch_release_metadata(args.tool_repo, args.tool_tag)
            tool_tag = tool_rel.tag

        if args.dry_run:
            action = "build local bundles" if args.bundle_only else "create GitHub release"
            print(f"[dry-run] Tool:     {args.tool_repo} @ {tool_tag}")
            if publish_full:
                latest_label = " [Latest]" if not args.bundle_only and not args.draft else ""
                print(f"[dry-run] Would {action} {tag}{latest_label} (full .ufw bundles)")
                print(f"[dry-run]   Firmware: {args.fw_repo} @ {fw_tag} ({full_bundle_name})")
                for target in PLATFORMS:
                    print(f"[dry-run]   Bundle:   dist/{target.zip_name(tag)} ({target.label})")
                print("[dry-run]   Checksum: dist/SHA256SUMS")
            if publish_patches:
                latest_label = " [--latest=false]" if not args.bundle_only and not args.draft else ""
                print(f"[dry-run] Would {action} {patch_tag}{latest_label} (patch bundles)")
                print(f"[dry-run]   Firmware: {args.fw_repo} @ {fw_patch_tag} ({patch_bundle_name})")
                for target in PLATFORMS:
                    print(f"[dry-run]   Bundle:   dist/patches/{target.zip_name(patch_tag)} ({target.label})")
                print("[dry-run]   Checksum: dist/patches/SHA256SUMS")
            return 0

        with tempfile.TemporaryDirectory(prefix="bf-uv-5r-mini-bundle-") as tmp:
            tmp_dir = Path(tmp)
            tool_stage = tmp_dir / "tool"
            tool_stage.mkdir()

            if args.local_tool_dir is not None:
                tool_source = args.local_tool_dir.resolve()
                if not tool_source.is_dir():
                    raise FileNotFoundError(f"Local tool directory not found: {tool_source}")
                for item in tool_source.iterdir():
                    if item.is_file() and (
                        item.name.startswith("open-ht-tool-") or item.name == "SHA256SUMS"
                    ):
                        shutil.copy2(item, tool_stage / item.name)
            else:
                download_release_patterns(
                    args.tool_repo,
                    tool_tag,
                    tool_stage,
                    ["open-ht-tool-*", "SHA256SUMS"],
                )

            full_payload: FirmwarePayload | None = None
            full_assets: list[Path] = []
            full_manifest: dict[str, list[str]] = {}

            if publish_full:
                fw_stage = tmp_dir / "fw_full"
                fw_extract = tmp_dir / "fw_full_extract"
                fw_stage.mkdir()
                fw_extract.mkdir()
                if args.local_fw_zip is not None:
                    fw_zip_path = args.local_fw_zip.resolve()
                    if not fw_zip_path.is_file():
                        raise FileNotFoundError(f"Local firmware zip not found: {fw_zip_path}")
                else:
                    assert fw_rel is not None and full_bundle_name is not None
                    patterns = [full_bundle_name]
                    if "SHA256SUMS" in fw_rel.asset_names:
                        patterns.append("SHA256SUMS")
                    download_release_patterns(args.fw_repo, fw_tag, fw_stage, patterns)
                    fw_sums = fw_stage / "SHA256SUMS"
                    if fw_sums.is_file():
                        verify_sha256sums(fw_sums, fw_stage)
                    fw_zip_path = fw_stage / full_bundle_name

                full_payload = extract_and_validate_fw_zip(
                    fw_zip_path,
                    fw_extract,
                    patches_only=False,
                )

                dist_dir = ROOT / "dist"
                for target in PLATFORMS:
                    old = dist_dir / target.zip_name(tag)
                    if old.exists():
                        old.unlink()
                full_assets, full_manifest = build_platform_bundles(
                    release_tag=tag,
                    fw_payload=full_payload,
                    tool_dir=tool_stage,
                    dist_dir=dist_dir,
                    fw_tag=fw_tag,
                    tool_tag=tool_tag,
                    verify_tool_sums=not args.skip_tool_checksums,
                )

            patch_payload: FirmwarePayload | None = None
            patch_assets: list[Path] = []
            patch_manifest: dict[str, list[str]] = {}

            if publish_patches:
                p_stage = tmp_dir / "fw_patches"
                p_extract = tmp_dir / "fw_patches_extract"
                p_stage.mkdir()
                p_extract.mkdir()
                extra_patch_files: list[Path] = []
                if local_patch_zip is not None:
                    if not local_patch_zip.is_file():
                        raise FileNotFoundError(f"Local patch zip not found: {local_patch_zip}")
                    patch_zip_path = local_patch_zip
                    extra_patch_files = local_extra_patches
                else:
                    assert fw_patch_rel is not None and patch_bundle_name is not None
                    json_names = find_patch_json_assets(fw_patch_rel.asset_names)
                    patterns = [patch_bundle_name, *json_names]
                    if "SHA256SUMS" in fw_patch_rel.asset_names:
                        patterns.append("SHA256SUMS")
                    download_release_patterns(args.fw_repo, fw_patch_tag, p_stage, patterns)
                    p_sums = p_stage / "SHA256SUMS"
                    if p_sums.is_file():
                        verify_sha256sums(p_sums, p_stage)
                    patch_zip_path = p_stage / patch_bundle_name
                    extra_patch_files = [
                        p_stage / name for name in json_names if (p_stage / name).is_file()
                    ]

                patch_payload = extract_and_validate_fw_zip(
                    patch_zip_path,
                    p_extract,
                    patches_only=True,
                    include_source_patch_zip=True,
                    extra_patch_files=extra_patch_files,
                )

                patches_dist = ROOT / "dist" / "patches"
                for target in PLATFORMS:
                    old = patches_dist / target.zip_name(patch_tag)
                    if old.exists():
                        old.unlink()
                patch_assets, patch_manifest = build_platform_bundles(
                    release_tag=patch_tag,
                    fw_payload=patch_payload,
                    tool_dir=tool_stage,
                    dist_dir=patches_dist,
                    fw_tag=fw_patch_tag,
                    tool_tag=tool_tag,
                    verify_tool_sums=not args.skip_tool_checksums,
                )

        for zip_name, members in full_manifest.items():
            print(f"[ok] dist/{zip_name} ({len(members)} entries)")
        for zip_name, members in patch_manifest.items():
            print(f"[ok] dist/patches/{zip_name} ({len(members)} entries)")

        if args.bundle_only:
            total = len(full_assets) + len(patch_assets)
            print(f"Created {total} release artifacts in dist/")
            return 0

        if publish_full:
            notes = make_release_notes(
                tag,
                args.fw_repo,
                fw_tag,
                args.tool_repo,
                tool_tag,
                full_assets,
                fw_payload=full_payload,
                release_repo=repo or DEFAULT_RELEASE_REPO,
            )
            notes_file = ROOT / "dist" / f"RELEASE_NOTES_{tag}.md"
            notes_file.write_text(notes, encoding="utf-8")
            try:
                cmd = build_gh_release_cmd(
                    tag,
                    f"bf-uv-5r-mini {tag} (FW {fw_tag} + open-ht-tool {tool_tag})",
                    notes_file,
                    full_assets,
                    repo=repo,
                    draft=args.draft,
                    is_latest=True,
                )
                run_cmd(cmd)
            finally:
                if notes_file.exists():
                    notes_file.unlink()
            print(f"Created GitHub release {tag}")

        if publish_patches:
            notes = make_release_notes(
                patch_tag,
                args.fw_repo,
                fw_patch_tag,
                args.tool_repo,
                tool_tag,
                patch_assets,
                fw_payload=patch_payload,
                release_repo=repo or DEFAULT_RELEASE_REPO,
            )
            notes_file = ROOT / "dist" / "patches" / f"RELEASE_NOTES_{patch_tag}.md"
            notes_file.write_text(notes, encoding="utf-8")
            try:
                cmd = build_gh_release_cmd(
                    patch_tag,
                    f"bf-uv-5r-mini {patch_tag} (FW {fw_patch_tag} + open-ht-tool {tool_tag})",
                    notes_file,
                    patch_assets,
                    repo=repo,
                    draft=args.draft,
                    is_latest=False,
                )
                run_cmd(cmd)
            finally:
                if notes_file.exists():
                    notes_file.unlink()
            print(f"Created GitHub release {patch_tag}")

    except (RuntimeError, FileNotFoundError, ValueError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
