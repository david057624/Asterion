use anyhow::{anyhow, Context, Result};
use plist::Value;
use std::{collections::BTreeMap, fs::File, io::{Cursor, Read}, path::Path};
use zip::ZipArchive;

#[derive(Debug, Clone, Default)]
pub struct FirmwareComponent {
    pub name: String,
    pub path: Option<String>,
}

#[derive(Debug, Clone, Default)]
pub struct FirmwareInfo {
    pub product_types: Vec<String>,
    pub version: Option<String>,
    pub build: Option<String>,
    pub identity_count: usize,
    pub components: Vec<FirmwareComponent>,
}

pub fn inspect_ipsw(path: &Path) -> Result<FirmwareInfo> {
    let file = File::open(path)
        .with_context(|| format!("Could not open {}", path.display()))?;
    let mut archive = ZipArchive::new(file)
        .context("The selected file is not a readable IPSW/ZIP archive")?;

    let mut manifest = archive
        .by_name("BuildManifest.plist")
        .context("BuildManifest.plist was not found in this IPSW")?;

    let mut manifest_bytes = Vec::new();
    manifest.read_to_end(&mut manifest_bytes)
        .context("Could not read BuildManifest.plist")?;
    let value = Value::from_reader(Cursor::new(manifest_bytes))
        .context("Could not parse BuildManifest.plist")?;
    let root = value
        .as_dictionary()
        .ok_or_else(|| anyhow!("Invalid BuildManifest.plist root"))?;

    let mut info = FirmwareInfo::default();

    if let Some(products) = root.get("SupportedProductTypes").and_then(Value::as_array) {
        for product in products.iter().filter_map(Value::as_string) {
            if !info.product_types.iter().any(|p| p == product) {
                info.product_types.push(product.to_owned());
            }
        }
    }

    info.version = root.get("ProductVersion")
        .and_then(Value::as_string).map(str::to_owned);
    info.build = root.get("ProductBuildVersion")
        .and_then(Value::as_string).map(str::to_owned);

    // Inventory component names and paths from every build identity. This does
    // not extract or execute firmware; it gives the boot loader a manifest map.
    let mut components = BTreeMap::<String, Option<String>>::new();
    if let Some(identities) = root.get("BuildIdentities").and_then(Value::as_array) {
        info.identity_count = identities.len();
        for identity in identities {
            let Some(manifest) = identity.as_dictionary()
                .and_then(|i| i.get("Manifest"))
                .and_then(Value::as_dictionary) else { continue };

            for (name, entry) in manifest {
                let component_path = entry.as_dictionary()
                    .and_then(|e| e.get("Info"))
                    .and_then(Value::as_dictionary)
                    .and_then(|i| i.get("Path"))
                    .and_then(Value::as_string)
                    .map(str::to_owned);

                components.entry(name.clone())
                    .and_modify(|existing| {
                        if existing.is_none() {
                            *existing = component_path.clone();
                        }
                    })
                    .or_insert(component_path);
            }
        }
    }

    info.components = components.into_iter()
        .map(|(name, path)| FirmwareComponent { name, path })
        .collect();

    Ok(info)
}
