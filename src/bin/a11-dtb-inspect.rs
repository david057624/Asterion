#[path = "../device_tree.rs"]
mod device_tree;

use anyhow::{bail, Context, Result};
use serde_json::json;
use std::{env, fs, path::PathBuf};

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let input = args.next().map(PathBuf::from)
        .context("Usage: a11-dtb-inspect <DeviceTree.d22ap.im4p-or-dtb>")?;
    if args.next().is_some() {
        bail!("Expected exactly one input file. Usage: a11-dtb-inspect <device-tree-file>");
    }

    let bytes = fs::read(&input)
        .with_context(|| format!("Could not read {}", input.display()))?;
    let tree = device_tree::parse_embedded_device_tree(&bytes)
        .with_context(|| format!("Could not parse a flattened device tree from {}", input.display()))?;
    let nodes = tree.hardware_inventory()
        .context("Could not decode the device tree hardware inventory")?;

    let report = json!({
        "source": input.file_name().and_then(|name| name.to_str()).unwrap_or("device-tree"),
        "model": tree.root_strings("model"),
        "compatible": tree.root_strings("compatible"),
        "hardware_node_count": nodes.len(),
        "nodes": nodes,
        "notes": [
            "Register addresses and sizes are decoded from parent address/size-cell properties.",
            "Interrupt entries are shown as raw cells; interrupt-controller-specific decoding is not yet implemented.",
            "This is a device-tree inventory, not a complete hardware model.",
            "Encrypted or compressed IM4P payloads must be decoded before this tool can inspect them."
        ]
    });

    println!("{}", serde_json::to_string_pretty(&report)?);
    Ok(())
}
