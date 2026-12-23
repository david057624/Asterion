use anyhow::{ensure, Context, Result};
use serde::Serialize;
use std::collections::BTreeMap;

const MAX_DEPTH: usize = 128;
const MAX_NODES: usize = 100_000;
const MAX_PROPERTIES_PER_NODE: usize = 16_384;

#[derive(Debug, Clone)]
struct Node {
    name: String,
    properties: BTreeMap<String, Vec<u8>>,
    children: Vec<Node>,
}

#[derive(Debug, Clone)]
pub struct AppleDeviceTree {
    root: Node,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RegisterRegion {
    pub base: u64,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct HardwareNode {
    pub path: String,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub compatible: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub status: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub device_type: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub registers: Vec<RegisterRegion>,
    /// Exact Apple reg payload, retained when its semantic layout is unknown.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reg_raw_hex: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub ranges: Vec<u64>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub interrupts: Vec<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub interrupt_parent: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub phandle: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cpu_id: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cluster_id: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cluster_core_id: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cluster_type: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cpu_state: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub main_cpus: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub interrupt_cells: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub aic_version: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ipid_mask_bytes: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_destinations_hex: Option<String>,
    /// Complete raw properties, hex encoded to preserve undocumented semantics.
    pub raw_properties_hex: BTreeMap<String, String>,
}

/// Parse Apple's native flattened device-tree serialization.
///
/// The input must be the decompressed payload of DeviceTree.<board>.im4p.
/// Each node is encoded as little-endian property/child counts followed by
/// 32-byte property names, length/value pairs, four-byte padding and children.
pub fn parse(data: &[u8]) -> Result<AppleDeviceTree> {
    ensure!(data.len() >= 8, "Apple device tree is shorter than its node header");
    let mut cursor = 0usize;
    let mut node_count = 0usize;
    let root = parse_node(data, &mut cursor, 0, &mut node_count)?;
    ensure!(!root.name.is_empty(), "Apple device-tree root has no name property");
    ensure!(cursor == data.len(), "Apple device tree has {} trailing bytes", data.len() - cursor);
    Ok(AppleDeviceTree { root })
}

impl AppleDeviceTree {
    pub fn root_strings(&self, property: &str) -> Vec<String> {
        self.root.properties.get(property)
            .map(|value| string_list(value)).unwrap_or_default()
    }

    pub fn hardware_inventory(&self) -> Result<Vec<HardwareNode>> {
        let mut nodes = Vec::new();
        let path = format!("/{}", self.root.name);
        walk(&self.root, &path, &mut nodes)?;
        Ok(nodes)
    }
}

fn parse_node(data: &[u8], cursor: &mut usize, depth: usize, total_nodes: &mut usize) -> Result<Node> {
    ensure!(depth <= MAX_DEPTH, "Apple device tree exceeds maximum nesting depth");
    *total_nodes = (*total_nodes).checked_add(1).context("Node count overflow")?;
    ensure!(*total_nodes <= MAX_NODES, "Apple device tree contains too many nodes");

    let property_count = read_u32(data, cursor)? as usize;
    let child_count = read_u32(data, cursor)? as usize;
    ensure!(property_count <= MAX_PROPERTIES_PER_NODE, "Node declares too many properties");
    ensure!(child_count <= MAX_NODES, "Node declares too many children");

    let mut properties = BTreeMap::new();
    for _ in 0..property_count {
        let name_end = (*cursor).checked_add(32).context("Property-name offset overflow")?;
        ensure!(name_end <= data.len(), "Truncated Apple device-tree property name");
        let name_field = &data[*cursor..name_end];
        *cursor = name_end;
        let name_len = name_field.iter().position(|b| *b == 0).unwrap_or(name_field.len());
        ensure!(name_len > 0, "Apple device tree contains an empty property name");
        let name = std::str::from_utf8(&name_field[..name_len])
            .context("Property name is not valid UTF-8")?.to_owned();

        let raw_length = read_u32(data, cursor)?;
        let value_length = (raw_length & 0x7fff_ffff) as usize;
        let value_end = (*cursor).checked_add(value_length).context("Property length overflow")?;
        ensure!(value_end <= data.len(), "Property {name} exceeds input length");
        let value = data[*cursor..value_end].to_vec();
        *cursor = align4(value_end)?;
        ensure!(*cursor <= data.len(), "Property padding exceeds input length");
        ensure!(!properties.contains_key(&name), "Duplicate property {name}");
        properties.insert(name, value);
    }

    let name = properties.get("name").and_then(|v| decode_string(v)).unwrap_or_default();
    let mut children = Vec::with_capacity(child_count.min(4096));
    for _ in 0..child_count {
        children.push(parse_node(data, cursor, depth + 1, total_nodes)?);
    }
    Ok(Node { name, properties, children })
}

fn walk(node: &Node, path: &str, output: &mut Vec<HardwareNode>) -> Result<()> {
    let compatible = node.properties.get("compatible").map(|v| string_list(v)).unwrap_or_default();
    let status = node.properties.get("status").and_then(|v| decode_string(v));
    let device_type = node.properties.get("device_type").and_then(|v| decode_string(v));
    let reg_raw_hex = node.properties.get("reg").map(|value| encode_hex(value));
    // The D22 machine reads peripheral MMIO reg entries as little-endian
    // u64 base/size pairs. Other nodes legitimately use 32-bit IDs or
    // different payloads, so retain their raw bytes instead of rejecting
    // the entire device tree or guessing their meaning.
    let registers = match node.properties.get("reg") {
        Some(value) if value.len() >= 16 && value.len() % 16 == 0 =>
            decode_registers(value).with_context(|| format!("Invalid Apple reg property at {path}"))?,
        _ => Vec::new(),
    };
    let ranges = match node.properties.get("ranges") {
        Some(value) if value.len() % 8 == 0 => decode_ranges(value).unwrap_or_default(),
        _ => Vec::new(),
    };
    let interrupts = match node.properties.get("interrupts") {
        Some(value) if value.len() % 4 == 0 => decode_u32_list(value).unwrap_or_default(),
        _ => Vec::new(),
    };
    let interrupt_parent = property_u32(&node.properties, "interrupt-parent");
    let phandle = property_u32(&node.properties, "phandle")
        .or_else(|| property_u32(&node.properties, "AAPL,phandle"));
    let cpu_id = property_u32(&node.properties, "cpu-id");
    let cluster_id = property_u32(&node.properties, "cluster-id");
    let cluster_core_id = property_u32(&node.properties, "cluster-core-id");
    let cluster_type = node.properties.get("cluster-type").and_then(|v| decode_string(v));
    let cpu_state = node.properties.get("state").and_then(|v| decode_string(v));
    let main_cpus = property_u32(&node.properties, "#main-cpus");
    let interrupt_cells = property_u32(&node.properties, "#interrupt-cells");
    let aic_version = property_u32(&node.properties, "aic-version");
    let ipid_mask_bytes = node.properties.get("ipid-mask").map(Vec::len);
    let target_destinations_hex = node.properties.get("target-destinations").map(|v| encode_hex(v));
    let raw_properties_hex = node.properties.iter()
        .map(|(name, value)| (name.clone(), encode_hex(value)))
        .collect();

    if !compatible.is_empty() || status.is_some() || device_type.is_some()
        || !registers.is_empty() || reg_raw_hex.is_some()
        || !ranges.is_empty() || !interrupts.is_empty()
        || interrupt_parent.is_some() || phandle.is_some()
        || cpu_id.is_some() || cluster_id.is_some() || cluster_core_id.is_some()
        || cluster_type.is_some() || cpu_state.is_some() || main_cpus.is_some()
        || interrupt_cells.is_some() || aic_version.is_some() || ipid_mask_bytes.is_some()
        // Keep nodes whose interrupt-routing properties use packed Apple
        // encodings even when they cannot be reduced to a single u32.
        || node.properties.contains_key("interrupt-parent")
        || target_destinations_hex.is_some()
    {
        output.push(HardwareNode {
            path: path.to_owned(),
            compatible,
            status,
            device_type,
            registers,
            reg_raw_hex,
            ranges,
            interrupts,
            interrupt_parent,
            phandle,
            cpu_id,
            cluster_id,
            cluster_core_id,
            cluster_type,
            cpu_state,
            main_cpus,
            interrupt_cells,
            aic_version,
            ipid_mask_bytes,
            target_destinations_hex,
            raw_properties_hex,
        });
    }

    for (index, child) in node.children.iter().enumerate() {
        let component = if child.name.is_empty() { format!("unnamed-{index}") } else { child.name.clone() };
        walk(child, &format!("{path}/{component}"), output)?;
    }
    Ok(())
}

// The D22 iPhone X machine reads Apple's reg property as consecutive
// little-endian u64 base/size pairs (not standard FDT address/size cells).
fn encode_hex(value: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut output = String::with_capacity(value.len() * 2);
    for byte in value {
        output.push(HEX[(byte >> 4) as usize] as char);
        output.push(HEX[(byte & 0x0f) as usize] as char);
    }
    output
}

fn decode_registers(value: &[u8]) -> Result<Vec<RegisterRegion>> {
    ensure!(value.len() % 16 == 0, "Apple reg property must contain 64-bit base/size pairs");
    let mut regions = Vec::new();
    for tuple in value.chunks_exact(16) {
        regions.push(RegisterRegion {
            base: u64::from_le_bytes(tuple[..8].try_into()?),
            size: u64::from_le_bytes(tuple[8..16].try_into()?),
        });
    }
    Ok(regions)
}

fn decode_ranges(value: &[u8]) -> Result<Vec<u64>> {
    ensure!(value.len() % 8 == 0, "Apple ranges property is not a sequence of 64-bit values");
    Ok(value.chunks_exact(8).map(|chunk| u64::from_le_bytes(chunk.try_into().expect("eight-byte chunk"))).collect())
}

fn property_u32(properties: &BTreeMap<String, Vec<u8>>, name: &str) -> Option<u32> {
    let value = properties.get(name)?;
    if value.len() != 4 {
        // Apple reuses some property names for packed tuples. Preserve those
        // payloads in raw_properties_hex rather than failing the whole tree.
        return None;
    }
    Some(u32::from_le_bytes(value.as_slice().try_into().ok()?))
}

fn decode_u32_list(value: &[u8]) -> Result<Vec<u32>> {
    ensure!(value.len() % 4 == 0, "Property length is not a whole number of 32-bit values");
    Ok(value.chunks_exact(4).map(|v| u32::from_le_bytes(v.try_into().expect("four-byte chunk"))).collect())
}

fn decode_string(value: &[u8]) -> Option<String> {
    let end = value.iter().position(|byte| *byte == 0).unwrap_or(value.len());
    if end == 0 { return None; }
    Some(String::from_utf8_lossy(&value[..end]).into_owned())
}

fn string_list(value: &[u8]) -> Vec<String> {
    value.split(|byte| *byte == 0).filter(|v| !v.is_empty())
        .map(|v| String::from_utf8_lossy(v).into_owned()).collect()
}

fn read_u32(data: &[u8], cursor: &mut usize) -> Result<u32> {
    let end = (*cursor).checked_add(4).context("Apple device-tree cursor overflow")?;
    ensure!(end <= data.len(), "Unexpected end of Apple device tree");
    let value = u32::from_le_bytes(data[*cursor..end].try_into()?);
    *cursor = end;
    Ok(value)
}

fn align4(value: usize) -> Result<usize> {
    value.checked_add(3).map(|v| v & !3).context("Apple device-tree alignment overflow")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn put_u32(output: &mut Vec<u8>, value: u32) {
        output.extend_from_slice(&value.to_le_bytes());
    }

    fn put_property(output: &mut Vec<u8>, name: &str, value: &[u8]) {
        assert!(name.len() < 32);
        output.extend_from_slice(name.as_bytes());
        output.resize(output.len() + (32 - name.len()), 0);
        put_u32(output, value.len() as u32);
        output.extend_from_slice(value);
        while output.len() % 4 != 0 { output.push(0); }
    }

    fn node(properties: &[(&str, &[u8])], children: &[Vec<u8>]) -> Vec<u8> {
        let mut output = Vec::new();
        put_u32(&mut output, properties.len() as u32);
        put_u32(&mut output, children.len() as u32);
        for (name, value) in properties { put_property(&mut output, name, value); }
        for child in children { output.extend_from_slice(child); }
        output
    }

    fn val(value: u32) -> Vec<u8> { value.to_le_bytes().to_vec() }

    #[test]
    fn parses_apple_device_tree_paths_registers_ranges_and_interrupts() {
        let reg = [0x22e6_0000u64.to_le_bytes(), 0x1000u64.to_le_bytes()].concat();
        let uart = node(&[
            ("name", b"uart0\0"),
            ("compatible", b"apple,s5l-uart\0"),
            ("reg", &reg),
            ("interrupts", &val(42)),
            ("status", b"okay\0"),
        ], &[]);
        let ranges = [
            0u64.to_le_bytes(),
            0x2000_0000u64.to_le_bytes(),
            0x1000_0000u64.to_le_bytes(),
        ].concat();
        let aic_reg = [
            0x3210_0000u64.to_le_bytes(),
            0x8000u64.to_le_bytes(),
            0x3210_8000u64.to_le_bytes(),
            0x1000u64.to_le_bytes(),
        ].concat();
        let ipid_mask = vec![0u8; 48];
        let target_destinations = vec![1u8; 48];
        let aic = node(&[
            ("name", b"aic\0"),
            ("compatible", b"aic,1\0"),
            ("reg", &aic_reg),
            ("#main-cpus", &val(6)),
            ("#interrupt-cells", &val(1)),
            ("aic-version", &val(2)),
            ("ipid-mask", &ipid_mask),
            ("target-destinations", &target_destinations),
        ], &[]);
        let arm_io = node(&[("name", b"arm-io\0"), ("ranges", &ranges)], &[uart, aic]);
        let cpu = node(&[
            ("name", b"cpu0\0"),
            ("device_type", b"cpu\0"),
            ("compatible", b"apple,monsoon\0ARM,v8\0"),
            ("reg", &val(0)),
            ("cpu-id", &val(0)),
            ("cluster-id", &val(1)),
            ("cluster-core-id", &val(1)),
            ("cluster-type", b"P\0"),
            ("state", b"waiting\0"),
        ], &[]);
        let cpus = node(&[("name", b"cpus\0")], &[cpu]);
        let root = node(&[
            ("name", b"device-tree\0"),
            ("model", b"iPhone10,3\0"),
            ("compatible", b"apple,d22\0"),
            ("#address-cells", &val(2)),
            ("#size-cells", &val(2)),
        ], &[arm_io, cpus]);

        let tree = parse(&root).unwrap();
        assert_eq!(tree.root_strings("model"), vec!["iPhone10,3"]);
        let inventory = tree.hardware_inventory().unwrap();
        assert_eq!(inventory.len(), 5);
        assert_eq!(inventory[0].path, "/device-tree");
        assert_eq!(inventory[0].compatible, vec!["apple,d22"]);
        assert_eq!(inventory[1].path, "/device-tree/arm-io");
        assert_eq!(inventory[1].ranges, vec![0, 0x2000_0000, 0x1000_0000]);
        assert_eq!(inventory[2].path, "/device-tree/arm-io/uart0");
        assert_eq!(inventory[2].registers, vec![RegisterRegion { base: 0x22e6_0000, size: 0x1000 }]);
        assert_eq!(inventory[2].interrupts, vec![42]);
        assert_eq!(inventory[3].path, "/device-tree/arm-io/aic");
        assert_eq!(inventory[3].main_cpus, Some(6));
        assert_eq!(inventory[3].interrupt_cells, Some(1));
        assert_eq!(inventory[3].aic_version, Some(2));
        assert_eq!(inventory[3].ipid_mask_bytes, Some(48));
        assert_eq!(inventory[3].registers, vec![
            RegisterRegion { base: 0x3210_0000, size: 0x8000 },
            RegisterRegion { base: 0x3210_8000, size: 0x1000 },
        ]);
        assert_eq!(inventory[4].path, "/device-tree/cpus/cpu0");
        assert!(inventory[4].registers.is_empty());
        assert_eq!(inventory[4].reg_raw_hex.as_deref(), Some("00000000"));
        assert_eq!(inventory[4].cpu_id, Some(0));
        assert_eq!(inventory[4].cluster_id, Some(1));
        assert_eq!(inventory[4].cluster_core_id, Some(1));
        assert_eq!(inventory[4].cluster_type.as_deref(), Some("P"));
        assert_eq!(inventory[4].cpu_state.as_deref(), Some("waiting"));
    }

    #[test]
    fn preserves_packed_interrupt_parent_property() {
        let packed_parent = [0x24u32.to_le_bytes(), 0x4eu32.to_le_bytes()].concat();
        let baseband = node(&[
            ("name", b"baseband\0"),
            ("interrupt-parent", &packed_parent),
        ], &[]);
        let root = node(&[("name", b"device-tree\0")], &[baseband]);

        let tree = parse(&root).unwrap();
        let inventory = tree.hardware_inventory().unwrap();
        assert_eq!(inventory.len(), 1);
        assert_eq!(inventory[0].path, "/device-tree/baseband");
        assert_eq!(inventory[0].interrupt_parent, None);
        assert_eq!(
            inventory[0].raw_properties_hex.get("interrupt-parent").map(String::as_str),
            Some("240000004e000000")
        );
    }

    #[test]
    fn rejects_truncated_or_unreasonable_apple_tree() {
        assert!(parse(&[0; 20]).is_err());
        let mut malformed = Vec::new();
        put_u32(&mut malformed, 1);
        put_u32(&mut malformed, 0);
        assert!(parse(&malformed).is_err());
        let mut too_deep = node(&[("name", b"device-tree\0")], &[]);
        too_deep.truncate(too_deep.len() - 1);
        assert!(parse(&too_deep).is_err());
    }
}
