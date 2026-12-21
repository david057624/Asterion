use anyhow::{anyhow, Context, Result};
use plist::Value;
use std::{fs::File, path::Path};
use zip::ZipArchive;

#[derive(Debug, Clone, Default)]
pub struct FirmwareInfo {
    pub product_types: Vec<String>,
    pub version: Option<String>,
    pub build: Option<String>,
}

pub fn inspect_ipsw(path: &Path) -> Result<FirmwareInfo> {
    let file = File::open(path)
        .with_context(|| format!("Could not open {}", path.display()))?;
    let mut archive = ZipArchive::new(file)
        .context("The selected file is not a readable IPSW/ZIP archive")?;

    let mut manifest = archive
        .by_name("BuildManifest.plist")
        .context("BuildManifest.plist was not found in this IPSW")?;

    let value = Value::from_reader(&mut manifest)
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

    info.version = root
        .get("ProductVersion")
        .and_then(Value::as_string)
        .map(str::to_owned);

    info.build = root
        .get("ProductBuildVersion")
        .and_then(Value::as_string)
        .map(str::to_owned);

    Ok(info)
}
