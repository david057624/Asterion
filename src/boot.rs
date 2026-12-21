use anyhow::{bail, Context, Result};
use std::{fs, path::Path, process::Command};

const HAKIOS_URL: &str = "https://github.com/oosexgang/hakios-xnu-kernel.git";
const HAKIOS_DIR: &str = "$HOME/asterion-hakios";
const HAKIOS_REV: &str = "63fc2b4633bac3af8e57dadab9f5a8d4cb940438";
const IOS_16_5_IPSW_SIZE: u64 = 6_165_698_198;

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn check_wsl() -> Result<()> {
    #[cfg(windows)]
    {
        let output = Command::new("wsl.exe")
            .args(["--exec", "bash", "-lc", "command -v apt-get >/dev/null 2>&1 && uname -r | grep -qi 'microsoft-standard-WSL2'"])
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
    format!(r#"set -euo pipefail
trap 'rc=$?; if [ "$rc" -ne 0 ]; then echo; echo "Asterion setup/boot failed (exit $rc). Review the error above."; read -r -p "Press Enter to close this window..." _; fi' EXIT
sudo apt-get update
sudo apt-get install -y build-essential clang lld lz4 python3 git make qemu-system-arm qemu-system-gui qemu-efi-aarch64 7zip util-linux curl xz-utils
# Ubuntu may expose 7-Zip as 7zz; HakiOS unpack.sh calls the legacy 7z name.
if ! command -v 7z >/dev/null 2>&1 && command -v 7zz >/dev/null 2>&1; then
  sudo ln -sf "$(command -v 7zz)" /usr/local/bin/7z
fi
command -v lld-link >/dev/null 2>&1 || {{ echo "lld-link is missing; install the LLVM lld package." >&2; exit 1; }}
if [ ! -d "{dir}/.git" ]; then
  git clone "{url}" "{dir}"
fi
git -C "{dir}" fetch --depth 1 origin "{rev}"
git -C "{dir}" checkout --detach FETCH_HEAD
cd "{dir}"
echo
echo "Asterion: checking HakiOS build prerequisites…"
make doctor
"#, dir=HAKIOS_DIR, url=HAKIOS_URL, rev=HAKIOS_REV)
}

pub fn launch_ios16_5(ipsw_path: &Path) -> Result<()> {
    let metadata = fs::metadata(ipsw_path)
        .with_context(|| format!("Cannot read downloaded IPSW at {}", ipsw_path.display()))?;
    if metadata.len() != IOS_16_5_IPSW_SIZE {
        bail!(
            "The selected file is {} bytes; HakiOS requires the exact iPhone X iOS 16.5 (20F66) IPSW size of {} bytes. Download the firmware again before booting.",
            metadata.len(),
            IOS_16_5_IPSW_SIZE
        );
    }
    let path = ipsw_path.to_str().context("Firmware path is not valid Unicode")?;
    let script = format!(
        r#"{} 
IPSW_WIN={}
IPSW=$(wslpath -a "$IPSW_WIN")
echo 'Asterion: extracting iPhone X iOS 16.5 (20F66) from the IPSW…'
sysimage/unpack.sh "$IPSW"
echo 'Asterion: building APFS system images from HakiOS prebuilt userland…'
PREBUILT=1 REST=1 SYSTEM=1 userland/build.sh
echo 'Asterion: building the iPhone-identity-aware EFI loader…'
make loader
mkdir -p logs
echo 'Asterion: launching Darwin 16.5 in QEMU. The screen may remain black for several minutes.'
if [ -n "${{WAYLAND_DISPLAY:-}}" ] || [ -n "${{DISPLAY:-}}" ]; then
  QEMU_NET=1 qemu/run-darwin.sh 1200 -display gtk 2>&1 | tee logs/qemu.log
else
  echo 'WSLg display not detected; starting VNC on localhost:5900 instead.'
  QEMU_NET=1 qemu/run-darwin.sh 1200 -display vnc=127.0.0.1:0 2>&1 | tee logs/qemu.log
fi
echo 'Asterion: QEMU session ended. Logs: logs/qemu.log. Press Enter to close.'
read"#,
        setup_and_clone(),
        shell_quote(path)
    );
    launch(&script)
}
