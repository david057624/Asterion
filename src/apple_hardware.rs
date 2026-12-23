//! Hardware identity and implementation gates for Asterion's Apple-device backend.
//!
//! The current iOS guest is still HakiOS on QEMU's generic `virt` machine.
//! These constants describe the intended iPhone X target; they do not claim
//! that Asterion already emulates these components.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AppleDeviceProfile {
    pub name: &'static str,
    pub product_type: &'static str,
    pub soc: &'static str,
    pub board_id: &'static str,
    pub firmware_version: &'static str,
    pub firmware_build: &'static str,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CpuCluster {
    pub core_name: &'static str,
    pub role: &'static str,
    pub cores: u8,
}

/// The intended jailbreak-capable target for the initial hardware backend.
pub const IPHONE_X: AppleDeviceProfile = AppleDeviceProfile {
    name: "iPhone X",
    product_type: "iPhone10,3",
    soc: "Apple T8015 (A11 Bionic)",
    board_id: "d22ap",
    firmware_version: "16.5",
    firmware_build: "20F66",
};

/// Public T8015 device-tree topology: four Mistral efficiency cores and two
/// Monsoon performance cores. This is identity data, not a QEMU CPU model.
pub const CPU_CLUSTERS: [CpuCluster; 2] = [
    CpuCluster {
        core_name: "Mistral",
        role: "Efficiency",
        cores: 4,
    },
    CpuCluster {
        core_name: "Monsoon",
        role: "Performance",
        cores: 2,
    },
];

/// Reference clock specified by the public T8015 device tree.
pub const REFERENCE_CLOCK_HZ: u32 = 24_000_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MmioRegion {
    pub name: &'static str,
    pub base: u64,
    pub size: u64,
}

/// T8015 MMIO ranges transcribed from the Linux T8015 device tree.
///
/// These are discovery data for the future QEMU machine. Listing a range here
/// does not mean Asterion has implemented its registers or behaviour.
pub const SOC_MMIO_REGIONS: [MmioRegion; 15] = [
    MmioRegion { name: "I2C0", base: 0x22E2_00000, size: 0x1000 },
    MmioRegion { name: "I2C1", base: 0x22E2_04000, size: 0x1000 },
    MmioRegion { name: "I2C2", base: 0x22E2_08000, size: 0x1000 },
    MmioRegion { name: "I2C3", base: 0x22E2_0C000, size: 0x1000 },
    MmioRegion { name: "UART0", base: 0x22E6_00000, size: 0x4000 },
    MmioRegion { name: "Apple Interrupt Controller", base: 0x2321_00000, size: 0x8000 },
    MmioRegion { name: "Power Manager", base: 0x2320_00000, size: 0x8C000 },
    MmioRegion { name: "AP GPIO / pinctrl", base: 0x2331_00000, size: 0x1000 },
    MmioRegion { name: "AOP GPIO / pinctrl", base: 0x2340_F0000, size: 0x4000 },
    MmioRegion { name: "SPMI", base: 0x2351_80700, size: 0x100 },
    MmioRegion { name: "NUB GPIO / pinctrl", base: 0x2351_F0000, size: 0x4000 },
    MmioRegion { name: "Mini power manager", base: 0x2352_00000, size: 0x84000 },
    MmioRegion { name: "Watchdog", base: 0x2352_B0000, size: 0x4000 },
    MmioRegion { name: "SART", base: 0x259C_50000, size: 0x10000 },
    MmioRegion { name: "NVMe / ANS", base: 0x259C_C0000, size: 0x40000 },
];

/// Apple-platform components that need QEMU device models or verified boot
/// behaviour before Asterion can claim it emulates an iPhone X.
pub const REQUIRED_COMPONENTS: [&str; 17] = [
    "A11 CPU model and Apple-specific system registers",
    "T8015 memory map, interconnect and DRAM controller",
    "BootROM / early boot and iBoot hand-off",
    "Apple interrupt controller (AIC), timers and SMP release",
    "Power manager (PMGR)",
    "Apple watchdog counters, bark interrupt and reset paths",
    "GPIO and pin control",
    "T8015 I2C and SPMI controllers",
    "USB device controller and DFU protocol",
    "NVMe / ANS storage controller",
    "Secure Enclave processor (SEP) and its firmware interface",
    "Secure boot, image loading and device-tree hand-off",
    "Apple display pipeline and panel timing",
    "A11 GPU execution and memory interfaces",
    "Touch, buttons and other platform input devices",
    "Per-device identity, persistent storage and reset behaviour",
    "Host-to-guest recovery and exploit test interface",
];

/// The D22 QEMU tree now contains a partial AIC v1 model. It supports the
/// basic MMIO IRQ path but is not yet validated with an iOS guest or multicore.
pub const PARTIAL_COMPONENTS: [&str; 5] = [
    "A11 CPU model and Apple-specific system registers",
    "Apple interrupt controller (AIC), timers and SMP release",
    "Apple S5L UART console and interrupt controller",
    "Power manager (PMGR)",
    "Apple watchdog counters, bark interrupt and reset paths",
];

pub const fn is_partial_component(name: &str) -> bool {
    let mut index = 0;
    while index < PARTIAL_COMPONENTS.len() {
        if const_str_eq(name, PARTIAL_COMPONENTS[index]) {
            return true;
        }
        index += 1;
    }
    false
}

const fn const_str_eq(left: &str, right: &str) -> bool {
    let left = left.as_bytes();
    let right = right.as_bytes();
    if left.len() != right.len() {
        return false;
    }
    let mut index = 0;
    while index < left.len() {
        if left[index] != right[index] {
            return false;
        }
        index += 1;
    }
    true
}

/// Kept false until a real T8015 QEMU machine exists and passes machine-level
/// tests. The UI and installer must not advertise an iPhone X guest before then.
pub const T8015_MACHINE_IMPLEMENTED: bool = false;

/// Returns how many required hardware blocks are implemented and verified.
/// Nothing in the current generic-virt backend qualifies.
pub const fn implemented_component_count() -> usize {
    0
}

/// Jailbreak installation must remain disabled until the machine and its
/// relevant early-boot/USB paths are implemented and independently tested.
pub const fn jailbreak_backend_ready() -> bool {
    T8015_MACHINE_IMPLEMENTED
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn target_matches_the_existing_hakios_firmware_identity() {
        assert_eq!(IPHONE_X.product_type, "iPhone10,3");
        assert_eq!(IPHONE_X.board_id, "d22ap");
        assert_eq!(IPHONE_X.firmware_version, "16.5");
        assert_eq!(IPHONE_X.firmware_build, "20F66");
    }

    #[test]
    fn t8015_cpu_topology_has_six_cores() {
        assert_eq!(CPU_CLUSTERS[0].core_name, "Mistral");
        assert_eq!(CPU_CLUSTERS[0].cores, 4);
        assert_eq!(CPU_CLUSTERS[1].core_name, "Monsoon");
        assert_eq!(CPU_CLUSTERS[1].cores, 2);
        assert_eq!(
            CPU_CLUSTERS.iter().map(|cluster| cluster.cores as usize).sum::<usize>(),
            6
        );
    }

    #[test]
    fn generic_virt_must_not_be_mistaken_for_an_apple_device() {
        assert!(!T8015_MACHINE_IMPLEMENTED);
        assert!(!jailbreak_backend_ready());
        assert_eq!(implemented_component_count(), 0);
        assert_eq!(REQUIRED_COMPONENTS.len(), 17);
    }

    #[test]
    fn partial_aic_model_is_not_counted_as_a_complete_hardware_block() {
        assert!(is_partial_component("A11 CPU model and Apple-specific system registers"));
        assert!(is_partial_component(
            "Apple interrupt controller (AIC), timers and SMP release"
        ));
        assert!(is_partial_component("Apple S5L UART console and interrupt controller"));
        assert!(is_partial_component("Power manager (PMGR)"));
        assert!(is_partial_component("Apple watchdog counters, bark interrupt and reset paths"));
        assert!(!is_partial_component("GPIO and pin control"));
        assert!(!is_partial_component("USB device controller and DFU protocol"));
        assert_eq!(implemented_component_count(), 0);
        assert!(!T8015_MACHINE_IMPLEMENTED);
    }

    #[test]
    fn t8015_mmio_inventory_has_no_overlapping_ranges() {
        assert_eq!(REFERENCE_CLOCK_HZ, 24_000_000);
        assert_eq!(SOC_MMIO_REGIONS.len(), 15);
        for (index, left) in SOC_MMIO_REGIONS.iter().enumerate() {
            let left_end = left.base + left.size;
            for right in SOC_MMIO_REGIONS.iter().skip(index + 1) {
                let right_end = right.base + right.size;
                assert!(
                    left_end <= right.base || right_end <= left.base,
                    "overlapping T8015 ranges: {} and {}",
                    left.name,
                    right.name
                );
            }
        }
    }
}
