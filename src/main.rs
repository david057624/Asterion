mod devices;
mod firmware;

use devices::{DeviceProfile, PROFILES};
use eframe::egui;
use firmware::{inspect_ipsw, FirmwareInfo};
use std::path::PathBuf;

#[derive(Default)]
struct AsterionApp {
    selected_device: usize,
    firmware_path: Option<PathBuf>,
    firmware: Option<FirmwareInfo>,
    status: String,
    error: Option<String>,
}

impl AsterionApp {
    fn import_ipsw(&mut self) {
        let Some(path) = rfd::FileDialog::new()
            .add_filter("iOS firmware", &["ipsw"])
            .pick_file()
        else {
            return;
        };

        self.status = "Inspecting IPSW…".into();
        self.error = None;

        match inspect_ipsw(&path) {
            Ok(info) => {
                self.status = format!(
                    "Read firmware metadata: {} ({})",
                    info.version.as_deref().unwrap_or("unknown iOS version"),
                    info.build.as_deref().unwrap_or("unknown build")
                );
                self.firmware_path = Some(path);
                self.firmware = Some(info);
            }
            Err(err) => {
                self.status.clear();
                self.error = Some(format!("{err:#}"));
            }
        }
    }
}

impl eframe::App for AsterionApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        egui::TopBottomPanel::top("header").show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.heading("ASTERION");
                ui.label("Experimental iPhone firmware research platform");
            });
        });

        egui::CentralPanel::default().show(ctx, |ui| {
            ui.add_space(12.0);
            ui.heading("Virtual device");

            egui::ComboBox::from_label("iPhone model")
                .selected_text(PROFILES[self.selected_device].name)
                .show_ui(ui, |ui| {
                    for (index, profile) in PROFILES.iter().enumerate() {
                        ui.selectable_value(&mut self.selected_device, index, profile.name);
                    }
                });

            let profile: &DeviceProfile = &PROFILES[self.selected_device];
            ui.group(|ui| {
                ui.label(format!("Hardware identifier: {}", profile.identifier));
                ui.label(format!("SoC: {}", profile.soc));
                ui.label(format!("CPU architecture: {}", profile.architecture));
            });

            ui.add_space(18.0);
            ui.heading("Firmware library");
            if ui.button("Import IPSW…").clicked() {
                self.import_ipsw();
            }

            if let Some(path) = &self.firmware_path {
                ui.label(format!("Selected file: {}", path.display()));
            }

            if let Some(info) = &self.firmware {
                ui.label(format!("iOS version: {}", info.version.as_deref().unwrap_or("Unknown")));
                ui.label(format!("Build: {}", info.build.as_deref().unwrap_or("Unknown")));
                ui.label(format!(
                    "Supported products: {}",
                    if info.product_types.is_empty() { "Not listed".into() } else { info.product_types.join(", ") }
                ));

                let compatible = info.product_types.iter().any(|p| p == profile.identifier);
                if compatible {
                    ui.colored_label(egui::Color32::GREEN, "The manifest lists this device identifier.");
                } else {
                    ui.colored_label(egui::Color32::YELLOW, "No exact match for this device identifier was found.");
                }

                ui.add_space(10.0);
                ui.heading("Boot component inventory");
                ui.label(format!(
                    "{} build identities · {} unique manifest components",
                    info.identity_count,
                    info.components.len()
                ));

                let required = ["iBSS", "iBEC", "KernelCache", "DeviceTree"];
                let present = required.iter().filter(|name| {
                    info.components.iter().any(|component| component.name == **name)
                }).count();

                ui.label(format!("Core boot components listed: {present}/{}", required.len()));
                if present == required.len() && compatible {
                    ui.colored_label(
                        egui::Color32::GREEN,
                        "Core component entries found for a compatible product. Firmware extraction and execution are not implemented yet."
                    );
                } else {
                    ui.colored_label(
                        egui::Color32::YELLOW,
                        "Boot inventory incomplete for this selection, or the IPSW does not match it."
                    );
                }

                egui::CollapsingHeader::new("Show manifest components")
                    .default_open(false)
                    .show(ui, |ui| {
                        egui::ScrollArea::vertical().max_height(180.0).show(ui, |ui| {
                            for component in &info.components {
                                ui.horizontal(|ui| {
                                    ui.strong(&component.name);
                                    ui.label(component.path.as_deref().unwrap_or("(path not provided)"));
                                });
                            }
                        });
                    });
            }

            ui.add_space(18.0);
            ui.separator();
            ui.heading("Emulation");
            ui.label("CPU execution, virtual hardware and the iOS boot process are not implemented yet.");
            ui.label("The manifest inventory is the first step toward selecting and loading device-specific boot components.");
            if !self.status.is_empty() {
                ui.label(&self.status);
            }
            if let Some(error) = &self.error {
                ui.colored_label(egui::Color32::LIGHT_RED, error);
            }
        });
    }
}

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([800.0, 700.0])
            .with_min_inner_size([640.0, 520.0]),
        ..Default::default()
    };

    eframe::run_native(
        "Asterion",
        options,
        Box::new(|_cc| Ok(Box::<AsterionApp>::default())),
    )
}
