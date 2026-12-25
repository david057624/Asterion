//! WSL2 diagnostic host integration; no inference of guest userspace boot.
use crate::instances::Instance;
use anyhow::{Context, Result};
use std::{
    fs,
    io::{Read, Seek, SeekFrom},
    path::PathBuf,
    process::{Child, ExitStatus},
};

#[cfg(windows)]
use std::{fs::OpenOptions, io::Write, path::Path, process::{Command, Stdio}, time::{SystemTime, UNIX_EPOCH}};

pub fn supported(instance: &Instance) -> bool {
    matches!(instance.product_type.as_str(), "iPhone10,3" | "iPhone10,6")
        && instance.ios_version == "16.5" && instance.build == "20F66"
}

fn runtime_root() -> Result<PathBuf> {
    if let Some(path) = std::env::var_os("ASTERION_D22_RUNTIME") {
        return Ok(PathBuf::from(path));
    }
    let exe = std::env::current_exe()?;
    Ok(exe.parent().context("Application directory unavailable")?.join("Runtime/d22"))
}

fn runtime_files_present() -> bool {
    cfg!(windows) && runtime_root().is_ok_and(|root| {
        root.join("qemu/d22-wsl-probe.py").is_file() && root.join("SHA256SUMS").is_file()
            && root.join("bin/qemu-system-aarch64").is_file()
    })
}

fn revision_matches(build: &str, expected: &str) -> bool {
    expected.len() == 40 && expected.bytes().all(|c| c.is_ascii_hexdigit()) &&
        build.lines().any(|line| line.strip_prefix("Asterion source revision: ") == Some(expected))
}

pub fn runtime_present() -> bool {
    if !runtime_files_present() { return false; }
    let expected = option_env!("ASTERION_BUILD_REVISION").or(option_env!("GITHUB_SHA"));
    match expected {
        Some(expected) => runtime_root().ok().and_then(|root| fs::read_to_string(root.join("BUILD.txt")).ok())
            .is_some_and(|build| revision_matches(&build, expected)),
        // Source builds may explicitly specify a development kit path. A
        // normal installed app never silently uses an unversioned old kit.
        None => std::env::var_os("ASTERION_D22_RUNTIME").is_some(),
    }
}

fn session_value(instance: &Instance) -> Option<serde_json::Value> {
    serde_json::from_slice(&fs::read(instance.root_dir().join("Logs/d22-status.json")).ok()?).ok()
}

pub struct ProbeSession {
    pub instance_id: String,
    pub host_log: PathBuf,
    instance: Instance,
    previous_session: Option<String>,
    child: Child,
}

impl ProbeSession {
    pub fn try_wait(&mut self) -> Result<Option<ExitStatus>> {
        Ok(self.child.try_wait()?)
    }

    /// Ignore a previous diagnostic's state file until this session emits its
    /// own unique session ID. No state in this API means userspace has booted.
    pub fn restore_evidence(&self) -> Option<&'static str> {
        let state = session_value(&self.instance)?;
        if self.previous_session.as_deref() == state["session"].as_str() { return None; }
        let name = state["log"].as_str()?;
        if !name.starts_with("d22-") || !name.ends_with(".log") ||
            !name.bytes().all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)) {
            return None;
        }
        let mut log = fs::File::open(self.instance.root_dir().join("Logs").join(name)).ok()?;
        let len = log.metadata().ok()?.len();
        // Probe logs are append-only and potentially long; bound UI reads.
        log.seek(SeekFrom::Start(len.saturating_sub(128 * 1024))).ok()?;
        let mut buffer = Vec::new();
        log.take(128 * 1024).read_to_end(&mut buffer).ok()?;
        classify_restore_log(&String::from_utf8_lossy(&buffer))
    }

    pub fn state_label(&self) -> Option<String> {
        let value = session_value(&self.instance)?;
        let session = value["session"].as_str()?;
        if self.previous_session.as_deref() == Some(session) {
            return None;
        }
        let stage = value["stage"].as_str()?;
        let log = value["log"].as_str().unwrap_or("d22 diagnostic log");
        let evidence = self.restore_evidence().unwrap_or("no recorded restore milestone");
        Some(format!("{} · {} · {} (normal iOS not verified)", stage, evidence, log))
    }
}

// Evidence from genuine serial lines, not from process creation or fabricated
// success markers. The restore ramdisk is NOT the installed system volume.
fn classify_restore_log(log: &str) -> Option<&'static str> {
    let root = log.contains("BSD root: md0") && log.contains("boot from ramdisk /dev/md0") &&
        log.contains("md0s1 mounting volume") && log.contains("handle_mount:");
    let init = log.contains("Darwin Ignition Sequence Version") && log.contains("libignition: 1:");
    if root && init { Some("restore PID 1 observed") }
    else if root { Some("restore APFS root mount observed") }
    else { None }
}

fn probe_args(distro: &str, launcher: &str, action: &str, instance: &str, virtual_probe: bool) -> Vec<String> {
    let mut args: Vec<String> = ["--distribution", distro, "--exec", "python3", launcher, action, instance]
        .into_iter().map(str::to_owned).collect();
    if virtual_probe {
        args.push("--virtual-driver-probe".to_owned());
    }
    args
}

#[cfg(windows)]
fn distro() -> Result<String> {
    let name = std::env::var("ASTERION_WSL_DISTRO").unwrap_or_else(|_| "Ubuntu-22.04".to_owned());
    anyhow::ensure!(!name.is_empty() && name.len() <= 64 && name.bytes().all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)),
                   "Invalid WSL distribution name");
    Ok(name)
}

#[cfg(windows)]
fn wsl_command() -> Result<Command> {
    use std::os::windows::process::CommandExt;
    let root = std::env::var_os("SystemRoot").context("Windows SystemRoot is missing")?;
    let exe = PathBuf::from(root).join("System32/wsl.exe");
    anyhow::ensure!(exe.is_file(), "WSL2 is not installed. See Windows-D22.txt; Asterion does not enable WSL automatically.");
    let mut command = Command::new(exe);
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    Ok(command)
}

fn parse_wsl_path(bytes: Vec<u8>) -> Result<String> {
    let value = String::from_utf8(bytes).context("WSL path is not UTF-8")?;
    let value = value.trim_end_matches(|c| c == '\r' || c == '\n');
    anyhow::ensure!(value.starts_with('/') && !value.contains('\r') && !value.contains('\n'), "Invalid WSL path returned");
    Ok(value.to_owned())
}

fn wsl_error_text(bytes: &[u8]) -> String {
    // wsl.exe itself may emit UTF-16LE errors, whereas Linux utilities use
    // UTF-8. Preserve readable missing-distro/feature errors in the GUI/log.
    let utf16 = bytes.starts_with(&[0xff, 0xfe]) ||
        (bytes.len() > 4 && bytes.len() % 2 == 0 && bytes.iter().skip(1).step_by(2).filter(|&&b| b == 0).count() > bytes.len() / 4);
    if utf16 {
        let start = if bytes.starts_with(&[0xff, 0xfe]) { 2 } else { 0 };
        let units: Vec<_> = bytes[start..].chunks_exact(2).map(|x| u16::from_le_bytes([x[0], x[1]])).collect();
        String::from_utf16_lossy(&units).trim().to_owned()
    } else {
        String::from_utf8_lossy(bytes).trim().to_owned()
    }
}

#[cfg(windows)]
fn wsl_path(distro: &str, path: &Path) -> Result<String> {
    // No shell command or string interpolation. wslpath obtains the exact
    // distribution path, preserving Windows spaces and non-ASCII filenames.
    let output = wsl_command()?.args(["--distribution", distro, "--exec", "wslpath", "-a", "-u"])
        .arg(path).output().context("Could not translate a Windows path through WSL2")?;
    anyhow::ensure!(output.status.success(), "Ubuntu-22.04 WSL path translation failed: {}. See Windows-D22.txt.",
                   wsl_error_text(if output.stderr.is_empty() { &output.stdout } else { &output.stderr }));
    parse_wsl_path(output.stdout)
}

#[cfg(windows)]
fn launcher_paths(instance: &Instance, launching: bool) -> Result<(String, String, String)> {
    anyhow::ensure!(supported(instance), "The experimental diagnostic only supports iPhone X iOS 16.5 (20F66)");
    anyhow::ensure!(runtime_files_present(), "The D22 WSL2 runtime kit is missing. Install the matching diagnostic installer and read Windows-D22.txt.");
    anyhow::ensure!(!launching || runtime_present(), "D22 runtime revision does not match this application. Install the same-workflow diagnostic installer.");
    let distro = distro()?;
    let launcher = wsl_path(&distro, &runtime_root()?.join("qemu/d22-wsl-probe.py"))?;
    let instance_path = wsl_path(&distro, &instance.root_dir())?;
    Ok((distro, launcher, instance_path))
}

pub fn start(instance: Instance) -> Result<ProbeSession> {
    #[cfg(windows)]
    {
        let logs = instance.root_dir().join("Logs");
        fs::create_dir_all(&logs)?;
        let time = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis();
        let host_log = logs.join(format!("d22-wsl-{time}-{}.log", std::process::id()));
        let mut log = OpenOptions::new().create_new(true).write(true).open(&host_log)?;
        let (distro, launcher, instance_path) = match launcher_paths(&instance, true) {
            Ok(paths) => paths,
            Err(error) => {
                writeln!(log, "D22 host preflight failed: {error:#}")?;
                return Err(error.context(format!("Host preflight log: {}", host_log.display())));
            }
        };
        let err = log.try_clone()?;
        let previous_session = session_value(&instance).and_then(|v| v["session"].as_str().map(str::to_owned));
        // This UI action is explicitly labeled virtual restore diagnostic.
        // There is no ordinary/signed iOS boot mode enabled by this patch.
        let child = wsl_command()?.args(probe_args(&distro, &launcher, "run", &instance_path, true))
            .stdin(Stdio::null()).stdout(Stdio::from(log)).stderr(Stdio::from(err)).spawn()
            .context("Could not launch the D22 WSL2 diagnostic")?;
        Ok(ProbeSession {
            instance_id: instance.id.clone(), host_log, instance, previous_session, child,
        })
    }
    #[cfg(not(windows))]
    {
        let _ = instance;
        anyhow::bail!("The GUI diagnostic launcher requires Windows 11 WSL2. Use qemu/run-d22.sh for development on Linux.")
    }
}

pub fn stop(instance: &Instance) -> Result<String> {
    #[cfg(windows)]
    {
        let (distro, launcher, instance_path) = launcher_paths(instance, false)?;
        let output = wsl_command()?.args(probe_args(&distro, &launcher, "stop", &instance_path, false))
            .output().context("Could not request that the owned WSL diagnostic stop")?;
        anyhow::ensure!(output.status.success(), "Stop request failed: {}", wsl_error_text(if output.stderr.is_empty() { &output.stdout } else { &output.stderr }));
        Ok(wsl_error_text(&output.stdout))
    }
    #[cfg(not(windows))]
    {
        let _ = instance;
        anyhow::bail!("The GUI diagnostic launcher requires Windows 11 WSL2")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_real_restore_serial_evidence_changes_diagnostic_milestone() {
        assert_eq!(classify_restore_log("QEMU started"), None);
        assert_eq!(classify_restore_log("Darwin Ignition Sequence Version 1.0.0\nlibignition: 1: arguments"), None);
        let root = "BSD root: md0, major 3, minor 0\ncontainer_rootmount:2389: boot from ramdisk /dev/md0\napfs_log_mount_unmount:2039: md0s1 mounting volume SydneyF20F66.arm64CustomerRamDisk\nhandle_mount:765: md0s1 vol-uuid: ...";
        assert_eq!(classify_restore_log(root), Some("restore APFS root mount observed"));
        assert_eq!(classify_restore_log(&format!("{root}\nDarwin Ignition Sequence Version 1.0.0\nlibignition: 1: arguments")), Some("restore PID 1 observed"));
    }

    #[test]
    fn runtime_revision_must_match_exact_application_revision() {
        let sha = "0123456789abcdef0123456789abcdef01234567";
        let build = format!("Asterion source revision: {sha}\nPlatform: WSL2\n");
        assert!(revision_matches(&build, sha));
        assert!(!revision_matches(&build, "a".repeat(40).as_str()));
        assert!(!revision_matches("", sha));
    }

    #[test]
    fn wslpath_result_preserves_spaces_unicode_and_rejects_multiline_error() {
        let path = "/mnt/c/Users/Exámple User & test/Asterion";
        assert_eq!(parse_wsl_path(format!("{path}\r\n").into_bytes()).unwrap(), path);
        assert!(parse_wsl_path(b"The distribution was not found\r\n".to_vec()).is_err());
        assert!(parse_wsl_path(b"/mnt/c/example\nother output\n".to_vec()).is_err());
        assert!(parse_wsl_path(vec![0xff]).is_err());
    }

    #[test]
    fn windows_missing_distro_errors_are_readable_in_utf8_and_utf16() {
        let error = "The distribution was not found";
        let wide: Vec<u8> = error.encode_utf16().flat_map(|c| c.to_le_bytes()).collect();
        assert_eq!(wsl_error_text(&wide), error);
        assert_eq!(wsl_error_text(error.as_bytes()), error);
    }

    #[test]
    fn windows_launch_keeps_paths_as_separate_arguments_without_shell() {
        let launcher = "/mnt/c/Program Files/Asterion/Runtime/d22/qemu/d22-wsl-probe.py";
        let instance = "/mnt/c/Users/Example User & test/AppData/Local/Asterion/Instances/iPhone10-3-20F66-123";
        let args = probe_args("Ubuntu-22.04", launcher, "run", instance, true);
        assert_eq!(args.iter().map(String::as_str).collect::<Vec<_>>(), vec!["--distribution", "Ubuntu-22.04", "--exec", "python3", launcher,
                              "run", instance, "--virtual-driver-probe"]);
        assert!(!args.iter().any(|a| a == "bash" || a == "-c"));
        let stop = probe_args("Ubuntu-22.04", launcher, "stop", instance, false);
        assert_eq!(stop[5..].iter().map(String::as_str).collect::<Vec<_>>(), vec!["stop", instance]);
    }
}
