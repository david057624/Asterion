use crate::firmware::inspect_ipsw;
use anyhow::{bail, Context, Result};
use std::{fs, path::Path, process::Command};
use zip::ZipArchive;

const HAKIOS_REV: &str = "63fc2b4633bac3af8e57dadab9f5a8d4cb940438";
const IOS_16_5_IPSW_SIZE: u64 = 6_165_698_198;
const IOS_16_5_IPSW_SHA256: &str =
    "c1091c401f67e3aa7cdfeb2cc19e6c79be3c957aae4e097a019e9ccea07d52f2";

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn validate_hakios_ipsw(path: &Path) -> Result<()> {
    let metadata = fs::metadata(path)
        .with_context(|| format!("Cannot read downloaded IPSW at {}", path.display()))?;
    if metadata.len() != IOS_16_5_IPSW_SIZE {
        bail!(
            "HakiOS requires the iPhone X iOS 16.5 (20F66) IPSW ({} bytes); the selected file is {} bytes.",
            IOS_16_5_IPSW_SIZE,
            metadata.len()
        );
    }

    let info = inspect_ipsw(path).context("The selected IPSW could not be validated")?;
    if info.version.as_deref() != Some("16.5") || info.build.as_deref() != Some("20F66") {
        bail!(
            "Wrong firmware build: HakiOS requires iOS 16.5 (20F66), but this IPSW reports {} ({}).",
            info.version.as_deref().unwrap_or("unknown version"),
            info.build.as_deref().unwrap_or("unknown build")
        );
    }
    if !info.product_types.iter().any(|product| product == "iPhone10,3") {
        bail!("This IPSW does not contain the iPhone10,3 identity required by HakiOS.");
    }

    let required_members = [
        "096-04088-077.dmg",
        "096-04666-078.dmg",
        "096-03536-083.dmg",
        "Firmware/all_flash/DeviceTree.d22ap.im4p",
    ];
    let file = fs::File::open(path)
        .with_context(|| format!("Could not open {}", path.display()))?;
    let mut archive = ZipArchive::new(file).context("The IPSW archive is damaged")?;
    for member in required_members {
        archive.by_name(member)
            .with_context(|| format!("The IPSW is missing required HakiOS input: {member}"))?;
    }
    Ok(())
}

fn check_wsl() -> Result<()> {
    #[cfg(windows)]
    {
        let output = Command::new("wsl.exe")
            .args([
                "--exec", "bash", "-lc",
                "command -v apt-get >/dev/null 2>&1 && uname -r | grep -qi 'microsoft-standard-WSL2'",
            ])
            .output()
            .context("Could not start WSL. Install WSL 2 with an Ubuntu distribution first.")?;
        if !output.status.success() {
            bail!("Asterion requires an Ubuntu or Debian WSL 2 distribution as the default WSL distribution.");
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        bail!("The integrated HakiOS launcher currently requires Windows and WSL 2.");
    }
}

fn launch(script: &str) -> Result<()> {
    check_wsl()?;
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        Command::new("wsl.exe")
            .args(["--exec", "bash", "-lc", script])
            .creation_flags(0x00000010)
            .spawn()
            .context("Could not launch the HakiOS build terminal")?;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let _ = script;
        unreachable!()
    }
}

fn setup_and_clone(instance_id: &str) -> String {
    let dir = format!("$HOME/.asterion/instances/{instance_id}/hakios");
    let template = r#"set -Eeuo pipefail
set -x
trap 'rc=$?; if [ "$rc" -ne 0 ]; then echo; echo "Asterion setup/boot failed (exit $rc). Review the stage logs above."; read -r -p "Press Enter to close this window..."; fi' EXIT
export DEBIAN_FRONTEND=noninteractive
ASTERION_STATE="$HOME/.asterion"
DEPS_MARKER="$ASTERION_STATE/hakios-qemu-dependencies-v2"
mkdir -p "$ASTERION_STATE"
echo "Asterion trace: dependency check complete; preparing HakiOS checkout."
deps_ok=1
for tool in python3 7z cc git lld-link qemu-system-aarch64 sha256sum websockify; do
  command -v "$tool" >/dev/null 2>&1 || deps_ok=0
done
if [ ! -f "$DEPS_MARKER" ] || [ "$deps_ok" -ne 1 ]; then
  echo "Asterion: installing HakiOS/QEMU dependencies (one-time setup)..."
  sudo apt-get update
  sudo apt-get install -y build-essential clang lld lz4 python3 git make qemu-system-arm qemu-system-gui qemu-efi-aarch64 7zip util-linux curl xz-utils libpulse0 novnc websockify
  if ! command -v 7z >/dev/null 2>&1 && command -v 7zz >/dev/null 2>&1; then
    sudo ln -sf "$(command -v 7zz)" /usr/local/bin/7z
  fi
  for tool in python3 7z cc git lld-link qemu-system-aarch64 sha256sum websockify; do
    command -v "$tool" >/dev/null 2>&1 || { echo "Required command missing after installation: $tool" >&2; exit 1; }
  done
  touch "$DEPS_MARKER"
else
  echo "Asterion: HakiOS/QEMU dependencies are already installed."
fi
HAKIOS_DIR="@@HAKIOS_DIR@@"
echo "Asterion trace: HAKIOS_DIR=$HAKIOS_DIR"
mkdir -p "$(dirname "$HAKIOS_DIR")"
echo "Asterion trace: checking Git checkout."
if [ ! -d "$HAKIOS_DIR/.git" ]; then
  if [ -e "$HAKIOS_DIR" ]; then
    echo "The instance HakiOS folder exists but is not a Git checkout: $HAKIOS_DIR" >&2
    exit 1
  fi
  echo "Asterion: downloading the pinned HakiOS source..."
  git clone --no-checkout "https://github.com/oosexgang/hakios-xnu-kernel.git" "$HAKIOS_DIR"
fi
echo "Asterion trace: reading pinned HakiOS revision."
actual=$(git -C "$HAKIOS_DIR" rev-parse HEAD 2>/dev/null || true)
if [ "$actual" != "63fc2b4633bac3af8e57dadab9f5a8d4cb940438" ]; then
  git -C "$HAKIOS_DIR" fetch --depth 1 origin "63fc2b4633bac3af8e57dadab9f5a8d4cb940438"
  git -C "$HAKIOS_DIR" checkout --detach FETCH_HEAD
fi
actual=$(git -C "$HAKIOS_DIR" rev-parse HEAD)
[ "$actual" = "63fc2b4633bac3af8e57dadab9f5a8d4cb940438" ] || { echo "HakiOS revision mismatch: $actual" >&2; exit 1; }
cd "$HAKIOS_DIR"
# Enable multi-threaded TCG and four guest CPUs for a more responsive iOS UI.
python3 - <<'PY'
from pathlib import Path
p = Path("qemu/run.sh")
s = p.read_text()
base = "-accel tcg,tb-size=${QEMU_TB_MB:-384}"
legacy = base + ",thread=multi"
optimized = "-accel tcg,tb-size=${QEMU_TB_MB:-384},thread=multi"
if optimized not in s:
    if legacy in s:
        s = s.replace(legacy, optimized, 1)
    elif base in s:
        s = s.replace(base, optimized, 1)
    else:
        raise SystemExit("Could not locate QEMU TCG accelerator option in " + str(p))
p.write_text(s)
if optimized not in p.read_text():
    raise SystemExit("Optimized TCG configuration verification failed.")
PY
mkdir -p logs
echo "Asterion: checking HakiOS build and QEMU prerequisites..."
make doctor 2>&1 | tee logs/doctor.log
"#;
    template.replace("@@HAKIOS_DIR@@", &dir)
}

pub fn launch_ios16_5(ipsw_path: &Path, instance_root: &Path, instance_id: &str) -> Result<()> {
    validate_hakios_ipsw(ipsw_path)?;
    anyhow::ensure!(
        instance_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-'),
        "Invalid instance identifier."
    );
    fs::create_dir_all(instance_root.join("System"))?;
    fs::create_dir_all(instance_root.join("Logs"))?;
    fs::create_dir_all(instance_root.join("Tools"))?;

    let ipsw = ipsw_path.to_str().context("Firmware path is not valid Unicode")?;
    let instance = instance_root.to_str().context("Instance path is not valid Unicode")?;
    let script = format!(
        r#"{}
IPSW_WIN={}
INSTANCE_WIN={}
IPSW=$(wslpath -a "$IPSW_WIN")
INSTANCE=$(wslpath -a "$INSTANCE_WIN")
[ -f "$IPSW" ] || {{ echo "WSL cannot access the selected IPSW: $IPSW_WIN" >&2; exit 1; }}
[ -d "$INSTANCE" ] || {{ echo "WSL cannot access the Asterion instance folder: $INSTANCE_WIN" >&2; exit 1; }}
echo
needs_unpack=0
for marker in sysimage/.done-rootfs sysimage/.done-cryptex sysimage/.done-cryptex-app; do
  [ -f "$marker" ] || needs_unpack=1
done
[ -s sysimage/DeviceTree.d22ap.im4p ] || needs_unpack=1
for directory in sysimage/rootfs sysimage/cryptex sysimage/cryptex-app; do
  [ -d "$directory" ] || needs_unpack=1
done
if [ "$needs_unpack" -eq 1 ]; then
  echo "Asterion: verifying the iOS 16.5 IPSW checksum (first extraction only)..."
  echo "{}  $IPSW" | sha256sum --check -
  free_kb=$(df -Pk "$HOME" | awk 'NR == 2 {{print $4}}')
  if [ -z "$free_kb" ] || [ "$free_kb" -lt 12582912 ]; then
    echo "At least 12 GiB must be free in the WSL Linux filesystem for first-time extraction." >&2
    exit 1
  fi
  echo "Asterion: extracting iPhone X iOS 16.5 (20F66) for this instance..."
  sysimage/unpack.sh "$IPSW" 2>&1 | tee logs/unpack.log
else
  echo "Asterion: reusing this instance's extracted iOS firmware."
fi
for marker in sysimage/.done-rootfs sysimage/.done-cryptex sysimage/.done-cryptex-app; do
  [ -f "$marker" ] || {{ echo "HakiOS unpack step did not create marker $marker" >&2; exit 1; }}
done
[ -s sysimage/DeviceTree.d22ap.im4p ] || {{ echo "Missing extracted device tree" >&2; exit 1; }}
for directory in sysimage/rootfs sysimage/cryptex sysimage/cryptex-app; do
  [ -d "$directory" ] || {{ echo "HakiOS output directory missing: $directory" >&2; exit 1; }}
done

# Generate Asterion's unlock job without changing the file timestamp unless it actually differs.
tmp_jobs=$(mktemp)
cat userland/rc.jobs.unlock > "$tmp_jobs"
printf '\n# Fallback: ask SpringBoard to dismiss the virtual lock screen.\n/redwood/bin/rwtouch wait 50 notify com.hakios.unlock &\n' >> "$tmp_jobs"
if ! cmp -s "$tmp_jobs" userland/rc.jobs.asterion 2>/dev/null; then
  cp "$tmp_jobs" userland/rc.jobs.asterion
fi
rm -f "$tmp_jobs"

USERLAND_MARKER=".asterion-userland-ready"
if [ ! -s userland/root.apfs ] || [ ! -s userland/system.apfs ] || [ ! -f "$USERLAND_MARKER" ] || [ userland/rc.jobs.asterion -nt "$USERLAND_MARKER" ]; then
  echo "Asterion: preparing Darwin APFS images from the pinned prebuilt userland..."
  PREBUILT=1 REST=1 RC_JOBS=rc.jobs.asterion userland/build.sh 2>&1 | tee logs/userland.log
  touch "$USERLAND_MARKER"
else
  echo "Asterion: reusing this instance's prepared APFS images."
fi
for image in userland/root.apfs userland/system.apfs; do
  [ -s "$image" ] || {{ echo "HakiOS did not create $image" >&2; exit 1; }}
done
if [ ! -s xnuloader/loader.efi ] || [ sysimage/DeviceTree.d22ap.im4p -nt xnuloader/loader.efi ]; then
  echo "Asterion: generating the device identity and EFI loader..."
  xnuloader/mkidentity.sh sysimage/DeviceTree.d22ap.im4p 2>&1 | tee logs/identity.log
  make loader 2>&1 | tee logs/loader.log
else
  echo "Asterion: reusing this instance's identity-specific EFI loader."
fi
[ -s xnuloader/loader.efi ] || {{ echo "HakiOS did not create xnuloader/loader.efi" >&2; exit 1; }}
mkdir -p "$INSTANCE/System" "$INSTANCE/Logs"
cp userland/root.apfs userland/system.apfs xnuloader/loader.efi "$INSTANCE/System/"
cp sysimage/DeviceTree.d22ap.im4p "$INSTANCE/System/"
cp logs/*.log "$INSTANCE/Logs/" 2>/dev/null || true
echo
echo "Asterion: launching Darwin 16.5 in QEMU."
# Use WSL-assigned CPUs, capped at eight to avoid oversubscribing the host.
ASTERION_VCPUS="$(nproc)"
if [ "$ASTERION_VCPUS" -gt 4 ]; then ASTERION_VCPUS=4; fi
if [ "$ASTERION_VCPUS" -lt 4 ]; then ASTERION_VCPUS=4; fi
echo "Asterion: using $ASTERION_VCPUS guest CPUs and the 768 MiB TCG translation cache."
echo "This session can run for up to 24 hours. Close the QEMU window to end it sooner."
echo "Input: hold/drag the mouse to touch; H = Home; L = Lock; Up/Down = volume."
INSTANCE_SLOT={}
AUDIO_BACKEND=none
if [ -n "${{PULSE_SERVER:-}}" ] && find /usr/lib -type f -path '*/qemu/audio-pa.so' -print -quit 2>/dev/null | grep -q .; then
  AUDIO_BACKEND=pa
  echo "WSLg PulseAudio detected: guest audio will be routed to Windows."
else
  echo "No WSLg PulseAudio backend found: guest audio will be silent on the host."
fi
# Keep a loopback-only VNC endpoint for noVNC. The browser gateway is the
# only LAN-facing service; QEMU itself is never exposed directly.
websockify --web /usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900 > logs/remote-control.log 2>&1 &
REMOTE_PID=$!
trap 'kill "$REMOTE_PID" 2>/dev/null || true' EXIT
sleep 1
echo "Phone control gateway started on port 6080 (VNC stays on localhost)."
echo "On your phone, open: http://<PC-LAN-IP>:6080/vnc.html?autoconnect=true&resize=scale"
echo "For WSL2 NAT, follow the one-time Windows port-forwarding steps in the Asterion README."
if env | grep -Eq '^(WAYLAND_DISPLAY|DISPLAY)='; then
  echo "Using WSLg plus a loopback VNC mirror for phone control."
  set +e
  env -u WAYLAND_DISPLAY -u WAYLAND_SOCKET GDK_BACKEND=x11 QEMU_SMP="$ASTERION_VCPUS" CMDLINE="cpus=$ASTERION_VCPUS" QEMU_TB_MB=1536 QEMU_TCG_THREAD=multi QEMU_INSTANCE="$INSTANCE_SLOT" QEMU_NET=1 QEMU_RAM_GB=7 AUDIO="$AUDIO_BACKEND" qemu/run-darwin.sh 86400 -display gtk,zoom-to-fit=on,grab-on-hover=on -vnc 127.0.0.1:0,lossy=on,quality=5 </dev/null 2>&1 | tee logs/qemu.log
  qemu_status=$?
  set -e
else
  echo "WSLg was not detected; using VNC at 127.0.0.1:5900."
  echo "Virtual Ethernet networking remains enabled; audio output is unavailable in this fallback."
  set +e
  QEMU_SMP="$ASTERION_VCPUS" CMDLINE="cpus=$ASTERION_VCPUS" QEMU_TB_MB=768 QEMU_TCG_THREAD=multi QEMU_INSTANCE="$INSTANCE_SLOT" QEMU_NET=1 QEMU_RAM_GB=7 AUDIO=none qemu/run-darwin.sh 86400 -display vnc=127.0.0.1:0,lossy=on,quality=5 </dev/null 2>&1 | tee logs/qemu.log
  qemu_status=$?
  set -e
fi
cp logs/*.log "$INSTANCE/Logs/" 2>/dev/null || true
if [ "$qemu_status" -ne 0 ] && [ "$qemu_status" -ne 124 ]; then
  echo "QEMU exited with status $qemu_status. Review the instance Logs folder." >&2
  exit "$qemu_status"
fi
echo "Asterion: QEMU session ended. Instance files: $INSTANCE"
read -r -p "Press Enter to close this window..."
"#,
        setup_and_clone(instance_id),
        shell_quote(ipsw),
        shell_quote(instance),
        IOS_16_5_IPSW_SHA256,
        instance_id.rsplit('-').next().and_then(|value| value.parse::<u64>().ok()).unwrap_or(0) % 1000
    );
    launch(&script)
}
