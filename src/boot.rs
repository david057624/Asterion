use crate::firmware::inspect_ipsw;
use anyhow::{bail, Context, Result};
use std::{fs, path::Path, process::Command};
use zip::ZipArchive;

const HAKIOS_URL: &str = "https://github.com/oosexgang/hakios-xnu-kernel.git";
const HAKIOS_DIR: &str = "$HOME/asterion-hakios";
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
            "The selected file is {} bytes; HakiOS requires the iPhone X iOS 16.5 (20F66) IPSW ({} bytes). Download the firmware again.",
            metadata.len(),
            IOS_16_5_IPSW_SIZE
        );
    }

    let info = inspect_ipsw(path).context("The selected IPSW could not be validated")?;
    if info.version.as_deref() != Some("16.5") || info.build.as_deref() != Some("20F66") {
        bail!(
            "Wrong firmware build: this boot path requires iOS 16.5 (20F66), but the IPSW reports {} ({}).",
            info.version.as_deref().unwrap_or("unknown version"),
            info.build.as_deref().unwrap_or("unknown build")
        );
    }
    if !info.product_types.iter().any(|product| product == "iPhone10,3") {
        bail!("This IPSW does not contain the iPhone10,3 product identity required by the HakiOS iPhone X boot path.");
    }

    // These are the exact archive members consumed by HakiOS's pinned 16.5 unpacker.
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
        archive
            .by_name(member)
            .with_context(|| format!("The IPSW is missing required HakiOS input: {member}"))?;
    }
    Ok(())
}

fn check_wsl() -> Result<()> {
    #[cfg(windows)]
    {
        let output = Command::new("wsl.exe")
            .args([
                "--exec",
                "bash",
                "-lc",
                "command -v apt-get >/dev/null 2>&1 && uname -r | grep -qi 'microsoft-standard-WSL2'",
            ])
            .output()
            .context("Could not start WSL. Install WSL 2 with an Ubuntu distribution first.")?;
        if !output.status.success() {
            bail!("Asterion needs an Ubuntu or Debian WSL 2 distribution as your default WSL distribution. WSL 1 and non-APT distributions are not supported.");
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        bail!("The integrated HakiOS launcher currently requires the Windows build of Asterion and WSL 2.");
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

fn setup_and_clone() -> String {
    format!(
        r#"set -Eeuo pipefail
trap 'rc=$?; if [ "$rc" -ne 0 ]; then echo; echo "Asterion setup/boot failed (exit $rc). Review the stage logs above."; read -r -p "Press Enter to close this window..."; fi' EXIT
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update
sudo apt-get install -y build-essential clang lld lz4 python3 git make qemu-system-arm qemu-system-gui qemu-efi-aarch64 7zip util-linux curl xz-utils
# Some Ubuntu releases expose 7-Zip as 7zz; HakiOS scripts call the 7z command.
if ! command -v 7z >/dev/null 2>&1 && command -v 7zz >/dev/null 2>&1; then
  sudo ln -sf "$(command -v 7zz)" /usr/local/bin/7z
fi
for tool in python3 7z cc git lld-link qemu-system-aarch64 sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {{ echo "Required command missing after dependency installation: $tool" >&2; exit 1; }}
done
if [ ! -d "{dir}/.git" ]; then
  if [ -e "{dir}" ]; then
    echo "The HakiOS folder exists but is not a Git checkout: {dir}" >&2
    exit 1
  fi
  git clone "{url}" "{dir}"
fi
git -C "{dir}" fetch --depth 1 origin "{rev}"
git -C "{dir}" checkout --detach FETCH_HEAD
actual=$(git -C "{dir}" rev-parse HEAD)
[ "$actual" = "{rev}" ] || {{ echo "HakiOS revision mismatch: $actual" >&2; exit 1; }}
cd "{dir}"
# Keep HakiOS's touch swipe, then use its documented notification as a fallback
# in case the virtual touch device does not dismiss the first-boot lock screen.
cp userland/rc.jobs.unlock userland/rc.jobs.asterion
printf '\n# Fallback for QEMU: ask SpringBoard to dismiss the lock screen.\n/redwood/bin/rwtouch wait 50 notify com.hakios.unlock &\n' >> userland/rc.jobs.asterion
mkdir -p logs
echo "Asterion: checking HakiOS build and QEMU prerequisites..."
make doctor 2>&1 | tee logs/doctor.log
free_kb=$(df -Pk "$HOME" | awk 'NR == 2 {{print $4}}')
if [ -z "$free_kb" ] || [ "$free_kb" -lt 12582912 ]; then
  echo "At least 12 GiB must be free in the WSL Linux filesystem." >&2
  exit 1
fi
"#,
        dir = HAKIOS_DIR,
        url = HAKIOS_URL,
        rev = HAKIOS_REV
    )
}

pub fn launch_ios16_5(ipsw_path: &Path) -> Result<()> {
    validate_hakios_ipsw(ipsw_path)?;
    let path = ipsw_path
        .to_str()
        .context("Firmware path is not valid Unicode")?;
    let script = format!(
        r#"{} 
IPSW_WIN={}
IPSW=$(wslpath -a "$IPSW_WIN")
[ -f "$IPSW" ] || {{ echo "WSL cannot access the selected IPSW: $IPSW_WIN" >&2; exit 1; }}
echo
echo "Asterion: verifying the iOS 16.5 IPSW checksum..."
echo "{}  $IPSW" | sha256sum --check -
echo "Asterion: extracting iPhone X iOS 16.5 (20F66)..."
sysimage/unpack.sh "$IPSW" 2>&1 | tee logs/unpack.log
for marker in sysimage/.done-rootfs sysimage/.done-cryptex sysimage/.done-cryptex-app; do
  [ -f "$marker" ] || {{ echo "HakiOS unpack step did not create marker $marker" >&2; exit 1; }}
done
[ -s sysimage/DeviceTree.d22ap.im4p ] || {{ echo "HakiOS unpack step did not create a valid device tree" >&2; exit 1; }}
for directory in sysimage/rootfs sysimage/cryptex sysimage/cryptex-app; do
  [ -d "$directory" ] || {{ echo "HakiOS unpack step did not create directory $directory" >&2; exit 1; }}
done
echo "Asterion: building Darwin APFS images from HakiOS prebuilt userland..."
PREBUILT=1 REST=1 RC_JOBS=rc.jobs.asterion userland/build.sh 2>&1 | tee logs/userland.log
for image in userland/root.apfs userland/system.apfs; do
  [ -s "$image" ] || {{ echo "HakiOS did not create $image" >&2; exit 1; }}
done
echo "Asterion: generating the device identity from the extracted iPhone X device tree..."
xnuloader/mkidentity.sh sysimage/DeviceTree.d22ap.im4p 2>&1 | tee logs/identity.log
echo "Asterion: building the iPhone-identity-aware EFI loader..."
make loader 2>&1 | tee logs/loader.log
[ -s xnuloader/loader.efi ] || {{ echo "HakiOS did not create xnuloader/loader.efi" >&2; exit 1; }}
echo
echo "Asterion: launching Darwin 16.5 in QEMU."
echo "The first screen can remain black for several minutes while the emulated CPU starts iOS."
if env | grep -Eq '^(WAYLAND_DISPLAY|DISPLAY)='; then
  echo "Using the WSLg graphical display."
  set +e
  QEMU_NET=1 QEMU_RAM_GB=7 qemu/run-darwin.sh 1200 -display gtk 2>&1 | tee logs/qemu.log
  qemu_status=$?
  set -e
else
  echo "WSLg was not detected; using VNC at 127.0.0.1:5900."
  set +e
  QEMU_NET=1 QEMU_RAM_GB=7 qemu/run-darwin.sh 1200 -display vnc=127.0.0.1:0 2>&1 | tee logs/qemu.log
  qemu_status=$?
  set -e
fi
if [ "$qemu_status" -ne 0 ] && [ "$qemu_status" -ne 124 ]; then
  echo "QEMU exited with status $qemu_status. Review logs/qemu.log." >&2
  exit "$qemu_status"
fi
echo "Asterion: QEMU session ended. Full output: $PWD/logs/qemu.log"
read -r -p "Press Enter to close this window..."
"#,
        setup_and_clone(),
        shell_quote(path),
        IOS_16_5_IPSW_SHA256
    );
    launch(&script)
}
