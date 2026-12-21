use anyhow::{bail, Context, Result};
use std::{path::Path, process::Command};

const HAKIOS_URL: &str = "https://github.com/oosexgang/hakios-xnu-kernel.git";
const HAKIOS_DIR: &str = "$HOME/asterion-hakios";
const HAKIOS_REV: &str = "63fc2b4633bac3af8e57dadab9f5a8d4cb940438";

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn check_wsl() -> Result<()> {
    #[cfg(windows)]
    {
        let output = Command::new("wsl.exe").arg("--status").output()
            .context("Could not start WSL. Install WSL 2 with an Ubuntu distribution first.")?;
        if !output.status.success() {
            bail!("WSL is not ready. Install or start WSL 2 with Ubuntu, then try again.");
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
    format!(r#"set -e
sudo apt-get update
sudo apt-get install -y build-essential clang lld lz4 python3 git make qemu-system-arm qemu-efi-aarch64 7zip
if [ ! -d "{dir}/.git" ]; then
  git clone "{url}" "{dir}"
fi
git -C "{dir}" fetch --depth 1 origin "{rev}"
git -C "{dir}" checkout --detach FETCH_HEAD
cd "{dir}"
"#, dir=HAKIOS_DIR, url=HAKIOS_URL, rev=HAKIOS_REV)
}

pub fn launch_open_kernel() -> Result<()> {
    let script = format!(
        "{}\necho '\\nAsterion: building HakiOS open-kernel QEMU test…'\nmake doctor\nmake qemu-open\necho '\\nHakiOS QEMU session ended. Press Enter to close.'\nread",
        setup_and_clone()
    );
    launch(&script)
}

pub fn launch_ios16_5(ipsw_path: &Path) -> Result<()> {
    let path = ipsw_path.to_str().context("Firmware path is not valid Unicode")?;
    let script = format!(
        "{}\nIPSW_WIN={}\nIPSW=$(wslpath -a \"$IPSW_WIN\")\necho '\\nAsterion: unpacking your iOS 16.5 IPSW…'\nsysimage/unpack.sh \"$IPSW\"\nPREBUILT=1 REST=1 userland/build.sh\nmake loader\necho '\\nAsterion: starting iOS 16.5 in QEMU…'\nqemu/run-darwin.sh 1200 -display gtk\necho '\\nQEMU session ended. Press Enter to close.'\nread",
        setup_and_clone(),
        shell_quote(path)
    );
    launch(&script)
}
