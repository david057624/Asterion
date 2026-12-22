use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    fs,
    io::Write,
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Instance {
    pub id: String,
    pub name: String,
    pub device_name: String,
    pub product_type: String,
    pub soc: String,
    pub ios_version: String,
    pub build: String,
    pub signed: bool,
    pub created_unix: u64,
    pub boot_status: String,
}

impl Instance {
    pub fn root_dir(&self) -> PathBuf {
        instances_dir().join(&self.id)
    }

    pub fn ipsw_path(&self) -> PathBuf {
        self.root_dir().join("Firmware").join("firmware.ipsw")
    }

    pub fn supports_hakios(&self) -> bool {
        self.product_type == "iPhone10,3"
            && self.ios_version == "16.5"
            && self.build == "20F66"
    }

    pub fn qemu_monitor_port(&self) -> u16 {
        let slot = self.id.rsplit('-').next()
            .and_then(|value| value.parse::<u64>().ok())
            .unwrap_or(0) % 1000;
        4444 + (slot as u16 * 10)
    }

    pub fn is_running(&self) -> bool {
        let address = SocketAddr::from(([127, 0, 0, 1], self.qemu_monitor_port()));
        TcpStream::connect_timeout(&address, Duration::from_millis(80)).is_ok()
    }

    pub fn stop_qemu(&self) -> Result<()> {
        let address = SocketAddr::from(([127, 0, 0, 1], self.qemu_monitor_port()));
        let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(2))
            .with_context(|| format!("Could not connect to this instance's QEMU monitor on port {}. It may already be stopped.", self.qemu_monitor_port()))?;
        stream.set_write_timeout(Some(Duration::from_secs(2)))?;
        stream.write_all(b"quit\n")?;
        stream.flush()?;
        Ok(())
    }
}

pub fn app_data_dir() -> PathBuf {
    std::env::var_os("LOCALAPPDATA")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("Asterion")
}

pub fn instances_dir() -> PathBuf {
    app_data_dir().join("Instances")
}

pub fn load_instances() -> Result<Vec<Instance>> {
    let root = instances_dir();
    if !root.exists() {
        return Ok(Vec::new());
    }

    let mut instances = Vec::new();
    for entry in fs::read_dir(&root).with_context(|| format!("Could not read {}", root.display()))? {
        let entry = entry?;
        if !entry.file_type()?.is_dir() {
            continue;
        }
        let config = entry.path().join("instance.json");
        if !config.is_file() {
            continue;
        }
        let bytes = fs::read(&config).with_context(|| format!("Could not read {}", config.display()))?;
        let instance: Instance = serde_json::from_slice(&bytes)
            .with_context(|| format!("Invalid instance config: {}", config.display()))?;
        instances.push(instance);
    }
    instances.sort_by(|a, b| b.created_unix.cmp(&a.created_unix));
    Ok(instances)
}

pub fn create_instance(
    name: &str,
    device_name: &str,
    product_type: &str,
    soc: &str,
    ios_version: &str,
    build: &str,
    signed: bool,
    source_ipsw: &Path,
) -> Result<Instance> {
    anyhow::ensure!(source_ipsw.is_file(), "The downloaded IPSW could not be found.");
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    let millis = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis();
    let safe_product = product_type.replace(',', "-");
    let safe_build = build.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-').collect::<String>();
    let id = format!("{safe_product}-{safe_build}-{millis}");
    let root = instances_dir().join(&id);

    // Instance folders are created only after the user chooses Create instance.
    for folder in ["Firmware", "System", "Logs", "Tools"] {
        fs::create_dir_all(root.join(folder))
            .with_context(|| format!("Could not create instance folder {}", root.join(folder).display()))?;
    }

    let destination_ipsw = root.join("Firmware").join("firmware.ipsw");
    if fs::hard_link(source_ipsw, &destination_ipsw).is_err() {
        fs::copy(source_ipsw, &destination_ipsw)
            .with_context(|| format!("Could not copy firmware into {}", destination_ipsw.display()))?;
    }

    let instance = Instance {
        id,
        name: if name.trim().is_empty() {
            format!("{device_name} · iOS {ios_version}")
        } else {
            name.trim().to_owned()
        },
        device_name: device_name.to_owned(),
        product_type: product_type.to_owned(),
        soc: soc.to_owned(),
        ios_version: ios_version.to_owned(),
        build: build.to_owned(),
        signed,
        created_unix: now,
        boot_status: "Firmware prepared".to_owned(),
    };
    save_instance(&instance)?;
    Ok(instance)
}

pub fn save_instance(instance: &Instance) -> Result<()> {
    let root = instance.root_dir();
    fs::create_dir_all(&root)?;
    let target = root.join("instance.json");
    let bytes = serde_json::to_vec_pretty(instance)?;
    fs::write(&target, bytes)
        .with_context(|| format!("Could not save instance metadata to {}", target.display()))?;
    Ok(())
}
