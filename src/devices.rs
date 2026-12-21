#[derive(Clone, Copy)]
pub struct DeviceProfile {
    pub name: &'static str,
    pub identifier: &'static str,
    pub soc: &'static str,
    pub architecture: &'static str,
}

// Representative base models; Pro/Plus/mini variants can be added separately.
pub const PROFILES: [DeviceProfile; 8] = [
    DeviceProfile { name: "iPhone 7", identifier: "iPhone9,1", soc: "Apple A10 Fusion", architecture: "ARM64" },
    DeviceProfile { name: "iPhone X", identifier: "iPhone10,3", soc: "Apple A11 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 11", identifier: "iPhone12,1", soc: "Apple A13 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 12", identifier: "iPhone13,2", soc: "Apple A14 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 13", identifier: "iPhone14,5", soc: "Apple A15 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 14", identifier: "iPhone14,7", soc: "Apple A15 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 15", identifier: "iPhone15,4", soc: "Apple A16 Bionic", architecture: "ARM64" },
    DeviceProfile { name: "iPhone 16", identifier: "iPhone17,3", soc: "Apple A18", architecture: "ARM64" },
];
