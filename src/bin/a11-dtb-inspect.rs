#[path = "../apple_device_tree.rs"]
mod apple_device_tree;
#[path = "../device_tree.rs"]
mod device_tree;

use anyhow::{bail, Context, Result};
use serde_json::json;
use std::{env, fs, path::PathBuf};

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let input = args.next().map(PathBuf::from)
        .context("Usage: a11-dtb-inspect <decompressed-DeviceTree.bin-or-dtb>")?;
    if args.next().is_some() {
        bail!("Expected exactly one input file. Supply a decompressed Apple DeviceTree.bin or standard FDT/DTB.");
    }

    let bytes = fs::read(&input)
        .with_context(|| format!("Could not read {}", input.display()))?;
    let is_standard_fdt = bytes.get(..4) == Some(&[0xd0, 0x0d, 0xfe, 0xed]);

    let (format, model, compatible, nodes) = if is_standard_fdt {
        let tree = device_tree::parse_embedded_device_tree(&bytes)
            .context("Could not parse the standard FDT/DTB")?;
        let nodes = tree.hardware_inventory()
            .context("Could not decode the standard FDT/DTB hardware inventory")?;
        (
            "standard flattened device tree (FDT/DTB)",
            tree.root_strings("model"),
            tree.root_strings("compatible"),
            serde_json::to_value(nodes)?,
        )
    } else {
        let tree = apple_device_tree::parse(&bytes)
            .context("Could not parse Apple's decompressed flattened device tree")?;
        let nodes = tree.hardware_inventory()
            .context("Could not decode Apple's device-tree hardware inventory")?;
        (
            "Apple flattened device tree",
            tree.root_strings("model"),
            tree.root_strings("compatible"),
            serde_json::to_value(nodes)?,
        )
    };

    let node_count = nodes.as_array().map(Vec::len).unwrap_or(0);
    let report = json!({
        "source": input.file_name().and_then(|name| name.to_str()).unwrap_or("device-tree"),
        "format": format,
        "model": model,
        "compatible": compatible,
        "hardware_node_count": node_count,
        "nodes": nodes,
        "notes": [
            "Apple DeviceTree.im4p must first be extracted from the IPSW and its LZFSE payload decompressed.",
            "Register ranges and sizes are decoded using the parent node's address/size-cell properties.",
            "Interrupt entries are raw cells; Apple interrupt-controller-specific decoding is not yet implemented.",
            "This is a hardware inventory, not a complete hardware model."
        ]
    });

    println!("{}", serde_json::to_string_pretty(&report)?);
    Ok(())
}
