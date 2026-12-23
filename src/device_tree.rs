use anyhow::{bail, ensure, Context, Result};
use serde::Serialize;
use std::collections::BTreeMap;

const FDT_MAGIC: u32 = 0xd00d_feed;
const FDT_BEGIN_NODE: u32 = 1;
const FDT_END_NODE: u32 = 2;
const FDT_PROP: u32 = 3;
const FDT_NOP: u32 = 4;
const FDT_END: u32 = 9;
const FDT_HEADER_SIZE: usize = 40;

#[derive(Debug, Clone)]
pub struct FdtTree {
    root: FdtNode,
}

#[derive(Debug, Clone)]
struct FdtNode {
    name: String,
    properties: BTreeMap<String, Vec<u8>>,
    children: Vec<FdtNode>,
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
    pub interrupts: Vec<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub interrupt_parent: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub phandle: Option<u32>,
}

/// Parse a flattened device tree (DTB), or an uncompressed DTB embedded in an
/// Apple IM4P/IMG4 payload. This does not decrypt or decompress firmware.
pub fn parse_embedded_device_tree(data: &[u8]) -> Result<FdtTree> {
    if data.len() >= 4 && be_u32_at(data, 0)? == FDT_MAGIC {
        return parse_dtb(data).context("Input starts with an invalid flattened device tree");
    }

    let magic = FDT_MAGIC.to_be_bytes();
    let mut search_from = 0;
    let mut last_error = None;

    while search_from + magic.len() <= data.len() {
        let Some(relative) = data[search_from..]
            .windows(magic.len())
            .position(|window| window == magic)
        else {
            break;
        };
        let offset = search_from + relative;
        match parse_dtb(&data[offset..]) {
            Ok(tree) => return Ok(tree),
            Err(error) => last_error = Some(error),
        }
        search_from = offset + 1;
    }

    match last_error {
        Some(error) => Err(error).context("Found an FDT signature, but no valid device tree"),
        None => bail!("No flattened device tree signature (0xd00dfeed) was found in the input"),
    }
}

impl FdtTree {
    /// Return a string-list property from the root node, commonly model or compatible.
    pub fn root_strings(&self, property: &str) -> Vec<String> {
        self.root
            .properties
            .get(property)
            .map(|value| decode_string_list(value))
            .unwrap_or_default()
    }

    /// Decode hardware nodes, including MMIO ranges and raw interrupt cells.
    /// A node's reg property uses its parent's address/size cell counts.
    pub fn hardware_inventory(&self) -> Result<Vec<HardwareNode>> {
        let mut output = Vec::new();
        walk_node(&self.root, "/", 2, 1, &mut output)?;
        Ok(output)
    }
}

fn walk_node(
    node: &FdtNode,
    path: &str,
    parent_address_cells: usize,
    parent_size_cells: usize,
    output: &mut Vec<HardwareNode>,
) -> Result<()> {
    let compatible = node.properties.get("compatible")
        .map(|value| decode_string_list(value)).unwrap_or_default();
    let status = node.properties.get("status").and_then(|value| decode_string(value));
    let device_type = node.properties.get("device_type").and_then(|value| decode_string(value));
    let registers = match node.properties.get("reg") {
        Some(value) => decode_registers(value, parent_address_cells, parent_size_cells)
            .with_context(|| format!("Invalid reg property at {path}"))?,
        None => Vec::new(),
    };
    let interrupts = match node.properties.get("interrupts") {
        Some(value) => decode_u32_list(value)
            .with_context(|| format!("Invalid interrupts property at {path}"))?,
        None => Vec::new(),
    };
    let interrupt_parent = node.properties.get("interrupt-parent")
        .map(|value| decode_single_u32(value, "interrupt-parent")).transpose()?;
    let phandle = node.properties.get("phandle")
        .or_else(|| node.properties.get("linux,phandle"))
        .map(|value| decode_single_u32(value, "phandle")).transpose()?;

    if !compatible.is_empty() || status.is_some() || device_type.is_some()
        || !registers.is_empty() || !interrupts.is_empty()
        || interrupt_parent.is_some() || phandle.is_some()
    {
        output.push(HardwareNode {
            path: path.to_owned(),
            compatible,
            status,
            device_type,
            registers,
            interrupts,
            interrupt_parent,
            phandle,
        });
    }

    let address_cells = decode_cell_count(node, "#address-cells", 2)?;
    let size_cells = decode_cell_count(node, "#size-cells", 1)?;
    for child in &node.children {
        let child_path = if path == "/" {
            format!("/{}", child.name)
        } else {
            format!("{path}/{}", child.name)
        };
        walk_node(child, &child_path, address_cells, size_cells, output)?;
    }
    Ok(())
}

fn parse_dtb(data: &[u8]) -> Result<FdtTree> {
    ensure!(data.len() >= FDT_HEADER_SIZE, "DTB is shorter than its 40-byte header");
    ensure!(be_u32_at(data, 0)? == FDT_MAGIC, "Invalid DTB magic");

    let total_size = be_u32_at(data, 4)? as usize;
    let structure_offset = be_u32_at(data, 8)? as usize;
    let strings_offset = be_u32_at(data, 12)? as usize;
    let reserve_offset = be_u32_at(data, 16)? as usize;
    let version = be_u32_at(data, 20)?;
    let last_compatible_version = be_u32_at(data, 24)?;
    let strings_size = be_u32_at(data, 32)? as usize;
    let structure_size = be_u32_at(data, 36)? as usize;

    ensure!(total_size >= FDT_HEADER_SIZE, "Invalid DTB total size");
    ensure!(total_size <= data.len(), "DTB total size exceeds input length");
    ensure!(version >= 16, "Unsupported DTB version {version}");
    ensure!(last_compatible_version <= version, "DTB compatibility version is newer than its version");

    let structure_end = structure_offset.checked_add(structure_size)
        .context("DTB structure range overflow")?;
    let strings_end = strings_offset.checked_add(strings_size)
        .context("DTB strings range overflow")?;
    ensure!(structure_offset >= FDT_HEADER_SIZE && structure_end <= total_size,
        "DTB structure block is outside the declared image");
    ensure!(strings_offset >= FDT_HEADER_SIZE && strings_end <= total_size,
        "DTB strings block is outside the declared image");
    ensure!(reserve_offset >= FDT_HEADER_SIZE && reserve_offset < total_size,
        "DTB reservation-map offset is outside the image");

    let strings = &data[strings_offset..strings_end];
    let structure = &data[structure_offset..structure_end];
    let mut cursor = 0usize;
    let mut stack: Vec<FdtNode> = Vec::new();
    let mut root: Option<FdtNode> = None;
    let mut finished = false;

    while cursor < structure.len() {
        let token = read_be_u32(structure, &mut cursor)?;
        match token {
            FDT_BEGIN_NODE => {
                let name = read_c_string_aligned(structure, &mut cursor)?;
                stack.push(FdtNode { name, properties: BTreeMap::new(), children: Vec::new() });
            }
            FDT_END_NODE => {
                let completed = stack.pop().context("FDT_END_NODE without FDT_BEGIN_NODE")?;
                if let Some(parent) = stack.last_mut() {
                    parent.children.push(completed);
                } else {
                    ensure!(root.is_none(), "DTB contains more than one root node");
                    root = Some(completed);
                }
            }
            FDT_PROP => {
                let property_length = read_be_u32(structure, &mut cursor)? as usize;
                let name_offset = read_be_u32(structure, &mut cursor)? as usize;
                let name = string_at(strings, name_offset).context("Invalid DTB property name offset")?;
                let property_end = cursor.checked_add(property_length)
                    .context("DTB property length overflow")?;
                ensure!(property_end <= structure.len(), "DTB property exceeds structure block");
                let value = structure[cursor..property_end].to_vec();
                cursor = align4(property_end)?;
                ensure!(cursor <= structure.len(), "DTB property padding exceeds structure block");
                let node = stack.last_mut().context("FDT_PROP outside a node")?;
                ensure!(!node.properties.contains_key(&name),
                    "Duplicate property {name} in node {}", node.name);
                node.properties.insert(name, value);
            }
            FDT_NOP => {}
            FDT_END => {
                ensure!(stack.is_empty(), "FDT_END encountered before all nodes closed");
                finished = true;
                break;
            }
            other => bail!("Unknown FDT structure token 0x{other:08x}"),
        }
    }

    ensure!(finished, "DTB structure has no FDT_END token");
    let root = root.context("DTB contains no root node")?;
    ensure!(root.name.is_empty(), "DTB root node name must be empty");
    Ok(FdtTree { root })
}

fn decode_registers(value: &[u8], address_cells: usize, size_cells: usize) -> Result<Vec<RegisterRegion>> {
    ensure!(address_cells > 0 && address_cells <= 2,
        "Unsupported #address-cells value {address_cells}");
    ensure!(size_cells <= 2, "Unsupported #size-cells value {size_cells}");
    let cells_per_region = address_cells + size_cells;
    ensure!(cells_per_region > 0, "Empty reg tuple");
    ensure!(value.len() % (cells_per_region * 4) == 0,
        "reg property length is not a whole number of address/size tuples");

    let mut regions = Vec::new();
    for tuple in value.chunks_exact(cells_per_region * 4) {
        let base = decode_cells(&tuple[..address_cells * 4])?;
        let size = decode_cells(&tuple[address_cells * 4..])?;
        regions.push(RegisterRegion { base, size });
    }
    Ok(regions)
}

fn decode_cells(value: &[u8]) -> Result<u64> {
    match value.len() {
        0 => Ok(0),
        4 => Ok(u32::from_be_bytes(value.try_into()?) as u64),
        8 => Ok(u64::from_be_bytes(value.try_into()?)),
        length => bail!("Cannot decode a {length}-byte cell value as u64"),
    }
}

fn decode_cell_count(node: &FdtNode, property: &str, default: usize) -> Result<usize> {
    let Some(value) = node.properties.get(property) else { return Ok(default); };
    let count = decode_single_u32(value, property)? as usize;
    ensure!(count <= 2, "Unsupported {property} value {count}; maximum is two cells");
    Ok(count)
}

fn decode_single_u32(value: &[u8], property: &str) -> Result<u32> {
    ensure!(value.len() == 4, "{property} must contain exactly one 32-bit cell");
    Ok(u32::from_be_bytes(value.try_into()?))
}

fn decode_u32_list(value: &[u8]) -> Result<Vec<u32>> {
    ensure!(value.len() % 4 == 0, "Property length is not a whole number of cells");
    Ok(value.chunks_exact(4)
        .map(|cell| u32::from_be_bytes(cell.try_into().expect("four-byte chunk")))
        .collect())
}

fn decode_string(value: &[u8]) -> Option<String> {
    let end = value.iter().position(|byte| *byte == 0).unwrap_or(value.len());
    if end == 0 { return None; }
    Some(String::from_utf8_lossy(&value[..end]).into_owned())
}

fn decode_string_list(value: &[u8]) -> Vec<String> {
    value.split(|byte| *byte == 0).filter(|part| !part.is_empty())
        .map(|part| String::from_utf8_lossy(part).into_owned()).collect()
}

fn string_at(strings: &[u8], offset: usize) -> Result<String> {
    ensure!(offset < strings.len(), "String-table offset is out of range");
    let tail = &strings[offset..];
    let end = tail.iter().position(|byte| *byte == 0)
        .context("Unterminated string in DTB string table")?;
    Ok(String::from_utf8_lossy(&tail[..end]).into_owned())
}

fn read_c_string_aligned(data: &[u8], cursor: &mut usize) -> Result<String> {
    ensure!(*cursor <= data.len(), "Node name starts outside structure block");
    let tail = &data[*cursor..];
    let length = tail.iter().position(|byte| *byte == 0).context("Unterminated node name")?;
    let name = String::from_utf8(tail[..length].to_vec()).context("Node name is not valid UTF-8")?;
    *cursor = align4(cursor.checked_add(length + 1).context("Node name length overflow")?)?;
    ensure!(*cursor <= data.len(), "Node name padding exceeds structure block");
    Ok(name)
}

fn read_be_u32(data: &[u8], cursor: &mut usize) -> Result<u32> {
    let end = cursor.checked_add(4).context("DTB cursor overflow")?;
    ensure!(end <= data.len(), "Unexpected end of DTB structure");
    let value = u32::from_be_bytes(data[*cursor..end].try_into()?);
    *cursor = end;
    Ok(value)
}

fn be_u32_at(data: &[u8], offset: usize) -> Result<u32> {
    let end = offset.checked_add(4).context("DTB offset overflow")?;
    ensure!(end <= data.len(), "Unexpected end of DTB header");
    Ok(u32::from_be_bytes(data[offset..end].try_into()?))
}

fn align4(value: usize) -> Result<usize> {
    value.checked_add(3).map(|aligned| aligned & !3).context("DTB alignment overflow")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn push_u32(output: &mut Vec<u8>, value: u32) {
        output.extend_from_slice(&value.to_be_bytes());
    }

    fn push_string(output: &mut Vec<u8>, value: &str) {
        output.extend_from_slice(value.as_bytes());
        output.push(0);
        while output.len() % 4 != 0 { output.push(0); }
    }

    fn push_property(structure: &mut Vec<u8>, strings: &mut Vec<u8>, name: &str, value: &[u8]) {
        let name_offset = strings.len() as u32;
        strings.extend_from_slice(name.as_bytes());
        strings.push(0);
        push_u32(structure, FDT_PROP);
        push_u32(structure, value.len() as u32);
        push_u32(structure, name_offset);
        structure.extend_from_slice(value);
        while structure.len() % 4 != 0 { structure.push(0); }
    }

    fn sample_dtb() -> Vec<u8> {
        let mut structure = Vec::new();
        let mut strings = Vec::new();
        push_u32(&mut structure, FDT_BEGIN_NODE);
        push_string(&mut structure, "");
        push_property(&mut structure, &mut strings, "model", b"iPhone10,3\0");
        let mut cell = Vec::new();
        push_u32(&mut cell, 2);
        push_property(&mut structure, &mut strings, "#address-cells", &cell);
        cell.clear();
        push_u32(&mut cell, 2);
        push_property(&mut structure, &mut strings, "#size-cells", &cell);

        push_u32(&mut structure, FDT_BEGIN_NODE);
        push_string(&mut structure, "uart@100000000");
        push_property(&mut structure, &mut strings, "compatible", b"apple,s5l-uart\0simple-uart\0");
        let mut reg = Vec::new();
        push_u32(&mut reg, 1);
        push_u32(&mut reg, 0);
        push_u32(&mut reg, 0);
        push_u32(&mut reg, 0x1000);
        push_property(&mut structure, &mut strings, "reg", &reg);
        let mut interrupts = Vec::new();
        push_u32(&mut interrupts, 0);
        push_u32(&mut interrupts, 42);
        push_u32(&mut interrupts, 4);
        push_property(&mut structure, &mut strings, "interrupts", &interrupts);
        push_property(&mut structure, &mut strings, "status", b"okay\0");
        push_u32(&mut structure, FDT_END_NODE);
        push_u32(&mut structure, FDT_END_NODE);
        push_u32(&mut structure, FDT_END);

        let reserve_offset = FDT_HEADER_SIZE;
        let structure_offset = reserve_offset + 16;
        let strings_offset = structure_offset + structure.len();
        let total_size = strings_offset + strings.len();
        let mut dtb = Vec::with_capacity(total_size);
        push_u32(&mut dtb, FDT_MAGIC);
        push_u32(&mut dtb, total_size as u32);
        push_u32(&mut dtb, structure_offset as u32);
        push_u32(&mut dtb, strings_offset as u32);
        push_u32(&mut dtb, reserve_offset as u32);
        push_u32(&mut dtb, 17);
        push_u32(&mut dtb, 16);
        push_u32(&mut dtb, 0);
        push_u32(&mut dtb, strings.len() as u32);
        push_u32(&mut dtb, structure.len() as u32);
        dtb.extend_from_slice(&[0; 16]);
        dtb.extend_from_slice(&structure);
        dtb.extend_from_slice(&strings);
        dtb
    }

    #[test]
    fn parses_model_registers_and_interrupts() {
        let tree = parse_embedded_device_tree(&sample_dtb()).unwrap();
        assert_eq!(tree.root_strings("model"), vec!["iPhone10,3"]);
        let nodes = tree.hardware_inventory().unwrap();
        assert_eq!(nodes.len(), 1);
        assert_eq!(nodes[0].path, "/uart@100000000");
        assert_eq!(nodes[0].compatible, vec!["apple,s5l-uart", "simple-uart"]);
        assert_eq!(nodes[0].registers, vec![RegisterRegion { base: 0x1_0000_0000, size: 0x1000 }]);
        assert_eq!(nodes[0].interrupts, vec![0, 42, 4]);
        assert_eq!(nodes[0].status.as_deref(), Some("okay"));
    }

    #[test]
    fn locates_dtb_inside_uncompressed_wrapper() {
        let mut wrapped = b"IM4P-test-payload".to_vec();
        wrapped.extend_from_slice(&sample_dtb());
        let tree = parse_embedded_device_tree(&wrapped).unwrap();
        assert_eq!(tree.root_strings("model"), vec!["iPhone10,3"]);
    }

    #[test]
    fn rejects_corrupt_header_and_truncated_input() {
        assert!(parse_embedded_device_tree(b"not a device tree").is_err());
        let mut dtb = sample_dtb();
        dtb[4..8].copy_from_slice(&u32::MAX.to_be_bytes());
        assert!(parse_embedded_device_tree(&dtb).is_err());
        assert!(parse_embedded_device_tree(&sample_dtb()[..20]).is_err());
    }
}
