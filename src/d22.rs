use crate::instances::Instance;
use anyhow::{ensure, Context, Result};
use std::{fs, path::PathBuf, process::Command};

pub fn supports(instance: &Instance) -> bool {
    instance.product_type == "iPhone10,3"
        && instance.ios_version == "16.5"
        && instance.build == "20F66"
}

pub fn test_entry(instance: &Instance) -> Result<String> {
    ensure!(
        supports(instance),
        "Expected iPhone10,3 with iOS 16.5 (20F66)"
    );
    let ipsw = instance.ipsw_path();
    ensure!(ipsw.is_file(), "Missing firmware at {}", ipsw.display());
    let exe = std::env::current_exe()?;
    let qemu = std::env::var_os("D22_QEMU")
        .map(PathBuf::from)
        .unwrap_or_else(|| exe.with_file_name("D22").join("qemu-system-aarch64.exe"));
    ensure!(
        qemu.is_file(),
        "Set D22_QEMU to the native D22 QEMU executable or place it at {}",
        qemu.display()
    );

    // Embed the same scripts CI uses so installed builds need no source checkout.
    let tools = tempfile::tempdir()?;
    for (name, content) in [
        ("d22-boot.py", include_str!("../tools/d22-boot.py")),
        (
            "d22-ipsw-extract.py",
            include_str!("../tools/d22-ipsw-extract.py"),
        ),
        (
            "d22-img4-extract.py",
            include_str!("../tools/d22-img4-extract.py"),
        ),
        (
            "d22-macho-inspect.py",
            include_str!("../tools/d22-macho-inspect.py"),
        ),
    ] {
        fs::write(tools.path().join(name), content)?;
    }
    let mut command = Command::new("python");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let output = command
        .args(["-X", "utf8"])
        .arg(tools.path().join("d22-boot.py"))
        .arg("--qemu")
        .arg(qemu)
        .arg("--ipsw")
        .arg(ipsw)
        .arg("--logs")
        .arg(instance.root_dir().join("Logs"))
        .output()
        .context("Could not start Python. Install Python 3 with lzfse for D22 boot tests.")?;
    ensure!(
        output.status.success(),
        "D22 test failed. {}",
        String::from_utf8_lossy(&output.stderr).trim()
    );
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[ignore = "requires D22_QEMU and a local iPhone10,3 20F66 instance, replaces test logs"]
    fn local_entry() -> Result<()> {
        let instance = crate::instances::load_instances()?
            .into_iter()
            .find(supports)
            .context("No matching D22 instance")?;
        let summary = test_entry(&instance)?;
        println!("{summary}");
        assert!(summary.contains("XNU entry 0x471c4570 reached"));
        assert!(
            instance
                .root_dir()
                .join("Logs/d22-serial.log")
                .metadata()?
                .len()
                > 0
        );
        Ok(())
    }
}
