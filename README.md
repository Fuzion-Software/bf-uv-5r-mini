# bf-uv-5r-mini

Combined end-user release packager for the Baofeng UV-5R Mini (NRFB V0.05) custom firmware and flashing tool.

Each release command fetches:
- **Full firmware release** from [`Fuzion-Software/bf-uv-5r-mini-firmware-open`](https://github.com/Fuzion-Software/bf-uv-5r-mini-firmware-open) (`<fw_tag>`: `uv5r-mini-nrfb-v0.05-open-ht-*.zip`, containing `.ufw`, 10 `apps/*.app`, `apps/apps.toml`, `logo/boot.png`)
- **Patch firmware release** from [`Fuzion-Software/bf-uv-5r-mini-firmware-open`](https://github.com/Fuzion-Software/bf-uv-5r-mini-firmware-open) (`<fw_tag>-patches`: `uv5r-mini-nrfb-v0.05-open-ht-*-patch.zip`, `*.htp`, `*.patch.json`)
- **Tool binaries** from [`Fuzion-Software/open-ht-tool`](https://github.com/Fuzion-Software/open-ht-tool) (`open-ht-tool` CLI and available GUI builds, verified against `SHA256SUMS`)

and produces **two GitHub releases** per version (e.g. `v0.0.1` and `v0.0.1-patches`):
1. **`<version>` (marked Latest)** — ready-to-run per-platform full zips (`dist/`) + `SHA256SUMS`:
   - `windows-bf-uv-5r-mini-<version>.zip` — Windows (64-bit)
   - `mac-m1-bf-uv-5r-mini-<version>.zip` — Mac Apple Silicon (M1/M2/M3/M4)
   - `mac-intel-bf-uv-5r-mini-<version>.zip` — Mac Intel
   - `linux-x64-bf-uv-5r-mini-<version>.zip` — Linux x64
   - `linux-arm64-bf-uv-5r-mini-<version>.zip` — Linux ARM64
2. **`<version>-patches` (`--latest=false`)** — copyright-clean per-platform patch zips (`dist/patches/`, 0% stock `.ufw`) + `SHA256SUMS`:
   - `windows-bf-uv-5r-mini-<version>-patches.zip` — Windows (64-bit)
   - `mac-m1-bf-uv-5r-mini-<version>-patches.zip` — Mac Apple Silicon (M1/M2/M3/M4)
   - `mac-intel-bf-uv-5r-mini-<version>-patches.zip` — Mac Intel
   - `linux-x64-bf-uv-5r-mini-<version>-patches.zip` — Linux x64
   - `linux-arm64-bf-uv-5r-mini-<version>-patches.zip` — Linux ARM64

Inside every `<version>` zip, the tools are named `open-ht-tool` and `GUI_open-ht-tool` (`.app` on macOS, `.exe` on Windows, where available) alongside the **single, fully packaged** `uv5r-mini-nrfb-v0.05-open-ht-<fw_tag>.zip` (`.ufw` + all 10 apps + boot logo) and `QUICKSTART.txt`. Inside every `<version>-patches` zip, the firmware package is the single, fully packaged `uv5r-mini-nrfb-v0.05-open-ht-<fw_tag>-patch.zip` (`.htp` + optional incremental `.htp`s + all 10 apps + boot logo) with a patch-specific `QUICKSTART.txt`. Users just select that single `.zip` in `open-ht-tool` and it flashes everything automatically.

## Flashing Instructions

### 1. Download the Release

#### Option A — Installer Script (Recommended, Bypasses Browser Quarantine)

Download and run the installer script for your OS from the command line (this avoids browser quarantine flags), or double-click it after downloading:

- **macOS:**
  ```sh
  curl -fsSL -O https://raw.githubusercontent.com/Fuzion-Software/bf-uv-5r-mini/main/install.command
  chmod +x install.command
  ./install.command
  ```
  *(Or double-click [`install.command`](install.command) in Finder; pass an optional `[target_dir]` when running from Terminal.)*

- **Linux:**
  ```sh
  curl -fsSL -O https://raw.githubusercontent.com/Fuzion-Software/bf-uv-5r-mini/main/install.sh
  chmod +x install.sh
  ./install.sh
  ```
  *(Pass an optional `[target_dir]` to extract into a specific folder.)*

- **Windows (Command Prompt):**
  ```bat
  curl.exe -fsSL -o install.bat https://raw.githubusercontent.com/Fuzion-Software/bf-uv-5r-mini/main/install.bat
  install.bat
  ```
  *(Or in PowerShell: `Invoke-WebRequest -Uri https://raw.githubusercontent.com/Fuzion-Software/bf-uv-5r-mini/main/install.bat -OutFile install.bat; .\install.bat`. You can also double-click [`install.bat`](install.bat) or pass `[target_dir]`.)*

#### Option B — Direct Release Zip

Download and extract the zip for your computer from the [Releases](https://github.com/Fuzion-Software/bf-uv-5r-mini/releases) page.

- **macOS only (if downloaded via a web browser):** macOS Gatekeeper attaches a quarantine attribute to browser downloads and may block unsigned scripts or binaries ("cannot be opened because the developer cannot be verified"). Clear it in Terminal before running:
  ```sh
  # Clear quarantine on an extracted release folder:
  xattr -cr /path/to/extracted-folder

  # Or, if you downloaded install.command via a browser:
  xattr -cr ~/Downloads/install.command
  chmod +x ~/Downloads/install.command
  ```

### 2. Navigate to the Folder

Open the folder where the release was installed or extracted (containing the single packaged `uv5r-mini-nrfb-v0.05-open-ht-*.zip` — do **not** unzip it — plus `QUICKSTART.txt` and the flashing tools).

### 3. Plug the Radio In

Connect your Baofeng UV-5R Mini to your computer using the K1 USB programming cable (make sure the plug is seated firmly).

### 4. Put the Radio in `UPDATE...` Mode

Hold **PTT-A (top PTT) + `=`** while turning the radio **ON**. The display will show `UPDATE...`.

### 5. Open the GUI App

Launch the GUI app from the release folder:
- **macOS:** `GUI_open-ht-tool.app`
- **Windows:** `GUI_open-ht-tool.exe` *(if Windows SmartScreen prompts, click **More info** -> **Run anyway**)*
- **Linux:** `GUI_open-ht-tool`

### 6. Verify or Select the Radio / USB Port

Select **Baofeng UV-5R Mini** and verify the USB port (click **Detect Radio** if needed).

If the radio still cannot be detected, double-check that the K1 cable is firmly seated, the USB port/driver is recognized by your computer, and the radio display shows `UPDATE...`.

### 7. Select the Bundled `.zip` and Run

- **Full release (`<version>`):** Click **Full Install** (or **1. Flash Firmware**) and select `uv5r-mini-nrfb-v0.05-open-ht-*.zip` — it flashes the firmware, waits for reboot, installs all 10 overlay apps (CW, FM Radio, Channels, QT Scan, Search, Settings, Spectrum, BKG KO, Messages, Satellite), and updates the boot logo automatically.
- **Patches release (`<version>-patches`):** Click **Patch** and select `uv5r-mini-nrfb-v0.05-open-ht-*-patch.zip` — it reads your radio's current flash, patches in RAM, flashes, and auto-installs all 10 overlay apps + boot logo.

### 8. Individual Steps (Optional)

You can also select the same `.zip` directly in **2. Install All Apps** or **3. Update Boot Logo** at any time in normal standby mode.

### 9. Manage Channels

Use **Manage Channels** to program channels in the radio. It is designed to work with this firmware so that there is no need to use separate software such as CHIRP at the moment.

### Alternative — Command Line (CLI)

If you prefer the command line instead of the GUI:

```sh
# Full release (UPDATE... mode: hold PTT-A + = while powering ON) — flashes firmware + installs all 10 apps + logo:
./open-ht-tool flash uv5r-mini-nrfb-v0.05-open-ht-<version>.zip

# Patches release (UPDATE... mode) — dumps/caches, patches, flashes + installs all 10 apps + logo:
./open-ht-tool patch-flash uv5r-mini-nrfb-v0.05-open-ht-<version>-patch.zip

# Optional — re-install apps + boot logo only in normal standby mode:
./open-ht-tool install-all uv5r-mini-nrfb-v0.05-open-ht-<version>.zip
```
*(On Windows, run `open-ht-tool.exe` instead.)*

## Local Usage (`Taskfile` / Python)

Requires Python 3.11+ and GitHub CLI (`gh` authenticated for publishing).

```sh
# Run unit tests
go-task test

# Preview next release tags and zip outputs
go-task release:dry-run

# Build per-platform zips locally in dist/ without publishing
go-task bundle VERSION=v0.1.0
# (TAG=v0.1.0 is also supported anywhere VERSION is accepted)

# Build per-platform zips from local sibling firmware/tool builds
go-task bundle:local TAG=v0.1.0 LOCAL_FW_ZIP=../bf-uv-5r-mini-firmware/dist/uv5r-mini-nrfb-v0.05-open-ht-v0.2.0.zip

# Create and publish dual GitHub releases: <tag> (Latest) + <tag>-patches (--latest=false)
go-task release
go-task release TAG=v0.0.1
go-task release:minor
go-task release:draft
go-task release:patches    # publish only <tag>-patches (copyright-clean patches)
go-task release:full-only  # publish only <tag> (full .ufw bundles)
```

Pin specific upstream tags if needed:

```sh
go-task release VERSION=v0.2.0 FW_TAG=v0.1.0 TOOL_TAG=v0.1.0
```

## GitHub Actions

Run **Actions -> Release Bundled UV-5R Mini Package -> Run workflow** with:
- `version`: semver tag (`vX.Y.Z`) or bump level (`micro`, `minor`, `major`)
- `fw_tag`: upstream firmware tag or `latest`
- `tool_tag`: upstream `open-ht-tool` tag or `latest`
- `patches_only`: optional flag to build copyright-clean patch-only bundles (omits full `.ufw`)
- `draft`: optional draft release flag

*(If either upstream repository is private to the organization, add an `UPSTREAM_TOKEN` secret with read access to upstream releases.)*
