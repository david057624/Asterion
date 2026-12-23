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
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub ranges: Vec<u64>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub interrupts: Vec<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub interrupt_parent: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub phandle: Option<u32>,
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
        walk(&self.root, &path, 2, 1, &mut nodes)?;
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

fn walk(
    node: &Node,
    path: &str,
    parent_address_cells: usize,
    parent_size_cells: usize,
    output: &mut Vec<HardwareNode>,
) -> Result<()> {
    let compatible = node.properties.get("compatible").map(|v| string_list(v)).unwrap_or_default();
    let status = node.properties.get("status").and_then(|v| decode_string(v));
    let device_type = node.properties.get("device_type").and_then(|v| decode_string(v));
    let registers = match node.properties.get("reg") {
        Some(value) => decode_registers(value, parent_address_cells, parent_size_cells)
            .with_context(|| format!("Invalid reg property at {path}"))?,
        None => Vec::new(),
    };
    let ranges = match node.properties.get("ranges") {
        Some(value) => decode_ranges(value).with_context(|| format!("Invalid ranges property at {path}"))?,
        None => Vec::new(),
    };
    let interrupts = match node.properties.get("interrupts") {
        Some(value) => decode_u32_list(value).with_context(|| format!("Invalid interrupts property at {path}"))?,
        None => Vec::new(),
    };
    let interrupt_parent = node.properties.get("interrupt-parent")
        .map(|v| decode_single_u32(v, "interrupt-parent")).transpose()?;
    let phandle = node.properties.get("phandle")
        .or_else(|| node.properties.get("AAPL,phandle"))
        .map(|v| decode_single_u32(v, "phandle")).transpose()?;

    if !compatible.is_empty() || status.is_some() || device_type.is_some()
        || !registers.is_empty() || !ranges.is_empty() || !interrupts.is_empty()
        || interrupt_parent.is_some() || phandle.is_some()
    {
        output.push(HardwareNode {
            path: path.to_owned(),
            compatible,
            status,
            device_type,
            registers,
            ranges,
            interrupts,
            interrupt_parent,
            phandle,
        });
    }

    let address_cells = decode_cell_count(node, "#address-cells", 2)?;
    let size_cells = decode_cell_count(node, "#size-cells", 1)?;
    for (index, child) in node.children.iter().enumerate() {
        let component = if child.name.is_empty() { format!("unnamed-{index}") } else { child.name.clone() };
        walk(child, &format!("{path}/{component}"), address_cells, size_cells, output)?;
    }
    Ok(())
}

fn decode_registers(value: &[u8], address_cells: usize, size_cells: usize) -> Result<Vec<RegisterRegion>> {
    ensure!(address_cells > 0 && address_cells <= 2, "Unsupported #address-cells value {address_cells}");
    ensure!(size_cells <= 2, "Unsupported #size-cells value {size_cells}");
    let cells_per_region = address_cells + size_cells;
    ensure!(cells_per_region > 0, "Empty reg tuple");
    ensure!(value.len() % (cells_per_region * 4) == 0, "reg property is not a whole number of tuples");
    let mut regions = Vec::new();
    for tuple in value.chunks_exact(cells_per_region * 4) {
        regions.push(RegisterRegion {
            base: decode_cells(&tuple[..address_cells * 4])?,
            size: decode_cells(&tuple[address_cells * 4..])?,
        });
    }
    Ok(regions)
}

fn decode_ranges(value: &[u8]) -> Result<Vec<u64>> {
    ensure!(value.len() % 8 == 0, "Apple ranges property is not a sequence of 64-bit values");
    Ok(value.chunks_exact(8).map(|chunk| u64::from_le_bytes(chunk.try_into().expect("eight-byte chunk"))).collect())
}

fn decode_cells(value: &[u8]) -> Result<u64> {
    ensure!(value.len() <= 8 && value.len() % 4 == 0, "Cannot decode {} bytes as one or two cells", value.len());
    let mut output = 0u64;
    for (index, cell) in value.chunks_exact(4).enumerate() {
        output |= (u32::from_le_bytes(cell.try_into()?) as u64) << (index * 32);
    }
    Ok(output)
}

fn decode_cell_count(node: &Node, property: &str, default: usize) -> Result<usize> {
    let Some(value) = node.properties.get(property) else { return Ok(default); };
    let count = decode_single_u32(value, property)? as usize;
    ensure!(count <= 2, "Unsupported {property} value {count}; maximum is two cells");
    Ok(count)
}

fn decode_single_u32(value: &[u8], property: &str) -> Result<u32> {
    ensure!(value.len() == 4, "{property} must contain exactly one 32-bit value");
    Ok(u32::from_le_bytes(value.try_into()?))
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
        let arm_io = node(&[
            ("name", b"arm-io\0"),
            ("#address-cells", &val(2)),
            ("#size-cells", &val(2)),
            ("ranges", &ranges),
        ], &[uart]);
        let root = node(&[
            ("name", b"device-tree\0"),
            ("model", b"iPhone10,3\0"),
            ("compatible", b"apple,d22\0"),
            ("#address-cells", &val(2)),
            ("#size-cells", &val(2)),
        ], &[arm_io]);

        let tree = parse(&root).unwrap();
        assert_eq!(tree.root_strings("model"), vec!["iPhone10,3"]);
        let inventory = tree.hardware_inventory().unwrap();
        assert_eq!(inventory.len(), 2);
        assert_eq!(inventory[0].path, "/device-tree/arm-io");
        assert_eq!(inventory[0].ranges, vec![0, 0x2000_0000, 0x1000_0000]);
        assert_eq!(inventory[1].path, "/device-tree/arm-io/uart0");
        assert_eq!(inventory[1].registers, vec![RegisterRegion { base: 0x22e6_0000, size: 0x1000 }]);
        assert_eq!(inventory[1].interrupts, vec![42]);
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
