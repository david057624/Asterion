pub struct DeviceProfile {
    pub name: &'static str,
    pub identifier: &'static str,
    pub soc: &'static str,
    pub architecture: &'static str,
}

pub const PROFILES: [DeviceProfile; 5] = [
    DeviceProfile {
        name: "iPhone 7",
        identifier: "iPhone9,1",
        soc: "Apple A10 Fusion",
        architecture: "ARM64",
    },
    DeviceProfile {
        name: "iPhone X",
        identifier: "iPhone10,3",
        soc: "Apple A11 Bionic",
        architecture: "ARM64",
    },
    DeviceProfile {
        name: "iPhone 12",
        identifier: "iPhone13,2",
        soc: "Apple A14 Bionic",
        architecture: "ARM64",
    },
    DeviceProfile {
        name: "iPhone 14",
        identifier: "iPhone14,7",
        soc: "Apple A15 Bionic",
        architecture: "ARM64",
    },
    DeviceProfile {
        name: "iPhone 16",
        identifier: "iPhone17,3",
        soc: "Apple A18",
        architecture: "ARM64",
    },
];
