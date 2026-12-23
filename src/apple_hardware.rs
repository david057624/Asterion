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

/// Apple-platform components that need QEMU device models or verified boot
/// behaviour before Asterion can claim it emulates an iPhone X.
pub const REQUIRED_COMPONENTS: [&str; 15] = [
    "A11 CPU model and Apple-specific system registers",
    "T8015 memory map, interconnect and DRAM controller",
    "BootROM / early boot and iBoot hand-off",
    "Apple interrupt controller (AIC), timers and SMP release",
    "Power manager (PMGR), GPIO and watchdog",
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
        assert_eq!(REQUIRED_COMPONENTS.len(), 15);
    }
}
