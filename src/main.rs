mod devices;
mod firmware;

use devices::{DeviceProfile, PROFILES};
use eframe::egui;
use firmware::{inspect_ipsw, FirmwareInfo};
use std::path::PathBuf;

struct AsterionApp {
    selected_device: usize,
    firmware_path: Option<PathBuf>,
    firmware: Option<FirmwareInfo>,
    status: String,
    error: Option<String>,
}

impl Default for AsterionApp {
    fn default() -> Self {
        Self {
            selected_device: 0,
            firmware_path: None,
            firmware: None,
            status: "Ready · no firmware loaded".into(),
            error: None,
        }
    }
}

impl AsterionApp {
    fn import_ipsw(&mut self) {
        let Some(path) = rfd::FileDialog::new()
            .add_filter("iOS firmware", &["ipsw"])
            .pick_file()
        else {
            return;
        };

        self.status = "Inspecting firmware…".into();
        self.error = None;

        match inspect_ipsw(&path) {
            Ok(info) => {
                self.status = format!(
                    "Firmware loaded · {} ({})",
                    info.version.as_deref().unwrap_or("Unknown iOS"),
                    info.build.as_deref().unwrap_or("Unknown build")
                );
                self.firmware_path = Some(path);
                self.firmware = Some(info);
            }
            Err(err) => {
                self.status = "Firmware inspection failed".into();
                self.error = Some(format!("{err:#}"));
            }
        }
    }
}

fn apply_theme(ctx: &egui::Context) {
    let mut visuals = egui::Visuals::dark();
    visuals.panel_fill = egui::Color32::from_rgb(24, 24, 26);
    visuals.window_fill = egui::Color32::from_rgb(29, 29, 32);
    visuals.extreme_bg_color = egui::Color32::from_rgb(17, 17, 19);
    visuals.faint_bg_color = egui::Color32::from_rgb(37, 37, 40);
    visuals.override_text_color = Some(egui::Color32::from_rgb(232, 232, 235));
    visuals.widgets.noninteractive.bg_fill = egui::Color32::from_rgb(31, 31, 34);
    visuals.widgets.inactive.bg_fill = egui::Color32::from_rgb(48, 48, 52);
    visuals.widgets.hovered.bg_fill = egui::Color32::from_rgb(65, 65, 70);
    visuals.widgets.active.bg_fill = egui::Color32::from_rgb(83, 83, 89);
    visuals.widgets.noninteractive.fg_stroke.color = egui::Color32::from_rgb(190, 190, 196);
    visuals.widgets.inactive.fg_stroke.color = egui::Color32::from_rgb(220, 220, 224);
    visuals.widgets.hovered.fg_stroke.color = egui::Color32::WHITE;
    visuals.selection.bg_fill = egui::Color32::from_rgb(91, 91, 100);
    visuals.selection.stroke.color = egui::Color32::WHITE;
    visuals.window_stroke.color = egui::Color32::from_rgb(58, 58, 63);
    ctx.set_visuals(visuals);
}

fn section_title(ui: &mut egui::Ui, eyebrow: &str, title: &str) {
    ui.label(egui::RichText::new(eyebrow.to_uppercase())
        .size(10.0).strong().color(egui::Color32::from_rgb(145, 145, 153)));
    ui.add_space(3.0);
    ui.heading(egui::RichText::new(title).size(22.0).strong());
}

impl eframe::App for AsterionApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        apply_theme(ctx);

        egui::TopBottomPanel::top("topbar")
            .exact_height(58.0)
            .frame(egui::Frame::default().fill(egui::Color32::from_rgb(20, 20, 22)))
            .show(ctx, |ui| {
                ui.horizontal_centered(|ui| {
                    ui.add_space(14.0);
                    ui.label(egui::RichText::new("◈").size(23.0).strong()
                        .color(egui::Color32::from_rgb(205, 205, 211)));
                    ui.add_space(8.0);
                    ui.vertical(|ui| {
                        ui.label(egui::RichText::new("ASTERION").size(15.0).strong().extra_letter_spacing(2.0));
                        ui.label(egui::RichText::new("iOS RESEARCH WORKSPACE").size(9.0)
                            .color(egui::Color32::from_rgb(135, 135, 143)));
                    });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.add_space(16.0);
                        ui.label(egui::RichText::new("DEVELOPMENT BUILD").size(10.0).strong()
                            .color(egui::Color32::from_rgb(170, 170, 178)));
                    });
                });
            });

        egui::SidePanel::left("sidebar")
            .exact_width(204.0)
            .resizable(false)
            .frame(egui::Frame::default()
                .fill(egui::Color32::from_rgb(21, 21, 23))
                .inner_margin(egui::Margin::same(14)))
            .show(ctx, |ui| {
                ui.add_space(12.0);
                ui.label(egui::RichText::new("WORKSPACE").size(10.0).strong()
                    .color(egui::Color32::from_rgb(125, 125, 133)));
                ui.add_space(9.0);
                ui.add(egui::Button::new(egui::RichText::new("▦   Overview").strong())
                    .fill(egui::Color32::from_rgb(53, 53, 58))
                    .min_size(egui::vec2(ui.available_width(), 36.0)));
                ui.add_space(20.0);
                ui.label(egui::RichText::new("CONFIGURATION").size(10.0).strong()
                    .color(egui::Color32::from_rgb(125, 125, 133)));
                ui.add_space(9.0);
                ui.label("▣   Device profiles");
                ui.add_space(10.0);
                ui.label("▤   Firmware library");
                ui.add_space(20.0);
                ui.label(egui::RichText::new("EMULATION").size(10.0).strong()
                    .color(egui::Color32::from_rgb(125, 125, 133)));
                ui.add_space(9.0);
                ui.add_enabled(false, egui::Label::new("▷   Boot environment"));
                ui.add_enabled(false, egui::Label::new("▧   Virtual hardware"));
                ui.with_layout(egui::Layout::bottom_up(egui::Align::Min), |ui| {
                    ui.separator();
                    ui.label(egui::RichText::new("ASTERION  ·  v0.1.0-dev").size(10.0)
                        .color(egui::Color32::from_rgb(130, 130, 138)));
                    ui.label(egui::RichText::new("Experimental project").size(10.0)
                        .color(egui::Color32::from_rgb(105, 105, 113)));
                });
            });

        egui::CentralPanel::default()
            .frame(egui::Frame::default()
                .fill(egui::Color32::from_rgb(26, 26, 29))
                .inner_margin(egui::Margin::same(24)))
            .show(ctx, |ui| {
                egui::ScrollArea::vertical().show(ui, |ui| {
                    section_title(ui, "Workspace / Overview", "Device workspace");
                    ui.label(egui::RichText::new("Choose a target device and inspect its iOS firmware.")
                        .size(13.0).color(egui::Color32::from_rgb(157, 157, 165)));
                    ui.add_space(20.0);

                    ui.group(|ui| {
                        ui.set_min_width(ui.available_width());
                        ui.add_space(4.0);
                        ui.label(egui::RichText::new("TARGET DEVICE").size(10.0).strong()
                            .color(egui::Color32::from_rgb(145, 145, 153)));
                        ui.add_space(7.0);
                        ui.horizontal(|ui| {
                            ui.vertical(|ui| {
                                ui.label(egui::RichText::new("Select iPhone").size(17.0).strong());
                                ui.label(egui::RichText::new("Hardware profile").size(11.0)
                                    .color(egui::Color32::from_rgb(145, 145, 153)));
                            });
                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                egui::ComboBox::from_id_salt("device_picker")
                                    .width(210.0)
                                    .selected_text(format!("{}  ·  {}", PROFILES[self.selected_device].name, PROFILES[self.selected_device].soc))
                                    .show_ui(ui, |ui| {
                                        for (index, profile) in PROFILES.iter().enumerate() {
                                            ui.selectable_value(&mut self.selected_device, index, format!("{}  ·  {}", profile.name, profile.soc));
                                        }
                                    });
                            });
                        });
                        ui.separator();
                        let profile: &DeviceProfile = &PROFILES[self.selected_device];
                        ui.horizontal_wrapped(|ui| {
                            ui.label(egui::RichText::new("PRODUCT").size(9.0).strong()
                                .color(egui::Color32::from_rgb(135, 135, 143)));
                            ui.label(egui::RichText::new(profile.identifier).strong());
                            ui.add_space(12.0);
                            ui.label(egui::RichText::new("CHIP").size(9.0).strong()
                                .color(egui::Color32::from_rgb(135, 135, 143)));
                            ui.label(profile.soc);
                            ui.add_space(12.0);
                            ui.label(egui::RichText::new("ARCH").size(9.0).strong()
                                .color(egui::Color32::from_rgb(135, 135, 143)));
                            ui.label(profile.architecture);
                        });
                        ui.add_space(4.0);
                    });

                    ui.add_space(16.0);
                    ui.horizontal(|ui| {
                        ui.vertical(|ui| {
                            ui.heading(egui::RichText::new("Firmware library").size(18.0).strong());
                            ui.label(egui::RichText::new("Load an IPSW and inspect its build manifest.")
                                .size(12.0).color(egui::Color32::from_rgb(150, 150, 158)));
                        });
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if ui.button("＋  Import IPSW").clicked() {
                                self.import_ipsw();
                            }
                        });
                    });
                    ui.add_space(10.0);

                    let profile: &DeviceProfile = &PROFILES[self.selected_device];

                    if let Some(info) = &self.firmware {
                        ui.group(|ui| {
                            ui.set_min_width(ui.available_width());
                            ui.horizontal(|ui| {
                                ui.label(egui::RichText::new("LOADED FIRMWARE").size(10.0).strong()
                                    .color(egui::Color32::from_rgb(145, 145, 153)));
                                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                    ui.label(egui::RichText::new("●  INSPECTED").size(9.0).strong()
                                        .color(egui::Color32::from_rgb(165, 190, 170)));
                                });
                            });
                            ui.add_space(6.0);
                            ui.heading(egui::RichText::new(format!(
                                "iOS {}",
                                info.version.as_deref().unwrap_or("Unknown")
                            )).size(20.0));
                            ui.label(format!("Build {}", info.build.as_deref().unwrap_or("Unknown")));
                            if let Some(path) = &self.firmware_path {
                                ui.label(egui::RichText::new(path.display().to_string()).size(10.0)
                                    .color(egui::Color32::from_rgb(140, 140, 148)));
                            }
                            ui.separator();
                            let compatible = info.product_types.iter().any(|p| p == profile.identifier);
                            ui.horizontal_wrapped(|ui| {
                                ui.label(format!("{} build identities", info.identity_count));
                                ui.label("·");
                                ui.label(format!("{} manifest components", info.components.len()));
                                ui.label("·");
                                ui.label(if compatible { "Target identifier matches" } else { "Target identifier not found" });
                            });
                            let required = ["iBSS", "iBEC", "KernelCache", "DeviceTree"];
                            let present = required.iter().filter(|name| {
                                info.components.iter().any(|component| component.name == **name)
                            }).count();
                            ui.add_space(5.0);
                            ui.label(format!("Core boot entries  {present}/{}", required.len()));
                            egui::CollapsingHeader::new("View manifest components")
                                .default_open(false)
                                .show(ui, |ui| {
                                    egui::ScrollArea::vertical().max_height(190.0).show(ui, |ui| {
                                        for component in &info.components {
                                            ui.horizontal(|ui| {
                                                ui.label(egui::RichText::new(&component.name).strong());
                                                ui.label(component.path.as_deref().unwrap_or("Path unavailable"));
                                            });
                                        }
                                    });
                                });
                        });
                    } else {
                        ui.group(|ui| {
                            ui.set_min_width(ui.available_width());
                            ui.add_space(10.0);
                            ui.vertical_centered(|ui| {
                                ui.label(egui::RichText::new("▤").size(28.0)
                                    .color(egui::Color32::from_rgb(125, 125, 133)));
                                ui.add_space(5.0);
                                ui.label(egui::RichText::new("No firmware loaded").strong());
                                ui.label(egui::RichText::new("Import an IPSW to view its version, build and boot components.")
                                    .size(11.0).color(egui::Color32::from_rgb(145, 145, 153)));
                                ui.add_space(8.0);
                                if ui.button("Choose IPSW file").clicked() {
                                    self.import_ipsw();
                                }
                            });
                            ui.add_space(10.0);
                        });
                    }

                    ui.add_space(18.0);
                    ui.heading(egui::RichText::new("Jailbreak compatibility").size(18.0).strong());
                    ui.label(egui::RichText::new("Known public jailbreak support by device and firmware. A research demo or kernel exploit is not a released jailbreak.")
                        .size(11.0).color(egui::Color32::from_rgb(150, 150, 158)));
                    ui.add_space(8.0);
                    ui.group(|ui| {
                        ui.set_min_width(ui.available_width());
                        let (supported, tool, unavailable) = match profile.identifier {
                            "iPhone9,1" => ("iOS 15.0–15.8.8", "palera1n (checkm8)", "Other iOS versions: not supported on this model."),
                            "iPhone10,3" => ("iOS 15.0–16.7.16", "palera1n (checkm8)", "iOS 17 and newer: no public jailbreak."),
                            "iPhone13,2" => ("iOS 15.0–17.3.1", "Dopamine 3", "iOS 17.4 and newer: no public jailbreak."),
                            "iPhone14,7" => ("iOS 16.0–17.3.1", "Dopamine 3", "iOS 17.4 and newer: no public jailbreak."),
                            "iPhone17,3" => ("None currently known", "No public jailbreak", "No publicly released jailbreak for this device."),
                            _ => ("Unconfirmed", "Unknown", "Check the exact device and build before assuming support."),
                        };
                        ui.horizontal_wrapped(|ui| {
                            ui.label(egui::RichText::new("DEVICE").size(9.0).strong()
                                .color(egui::Color32::from_rgb(135, 135, 143)));
                            ui.label(egui::RichText::new(profile.name).strong());
                            ui.add_space(10.0);
                            ui.label(egui::RichText::new("CHIP").size(9.0).strong()
                                .color(egui::Color32::from_rgb(135, 135, 143)));
                            ui.label(profile.soc);
                        });
                        ui.separator();
                        ui.label(egui::RichText::new("PUBLICALLY JAILBREAKABLE").size(9.0).strong()
                            .color(egui::Color32::from_rgb(135, 135, 143)));
                        ui.label(egui::RichText::new(supported).size(14.0).strong());
                        ui.label(format!("Tool: {tool}"));
                        ui.add_space(3.0);
                        ui.label(egui::RichText::new(unavailable).size(11.0)
                            .color(egui::Color32::from_rgb(165, 165, 172)));
                        ui.add_space(4.0);
                        ui.label(egui::RichText::new("Compatibility is firmware-specific; this is a reference guide, not a jailbreak installer.")
                            .size(10.0).color(egui::Color32::from_rgb(130, 130, 138)));
                    });

                    ui.add_space(18.0);
                    ui.heading(egui::RichText::new("Boot environment").size(18.0).strong());
                    ui.add_space(8.0);
                    ui.group(|ui| {
                        ui.set_min_width(ui.available_width());
                        ui.horizontal(|ui| {
                            ui.label(egui::RichText::new("●").color(egui::Color32::from_rgb(190, 160, 125)));
                            ui.vertical(|ui| {
                                ui.label(egui::RichText::new("Not available yet").strong());
                                ui.label(egui::RichText::new("CPU execution, device emulation and the iOS boot chain are still under development.")
                                    .size(11.0).color(egui::Color32::from_rgb(150, 150, 158)));
                            });
                        });
                    });

                    ui.add_space(12.0);
                    ui.horizontal(|ui| {
                        ui.label(egui::RichText::new("STATUS").size(9.0).strong()
                            .color(egui::Color32::from_rgb(130, 130, 138)));
                        ui.label(egui::RichText::new(&self.status).size(11.0)
                            .color(egui::Color32::from_rgb(175, 175, 182)));
                    });
                    if let Some(error) = &self.error {
                        ui.colored_label(egui::Color32::LIGHT_RED, error);
                    }
                });
            });
    }
}

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1040.0, 760.0])
            .with_min_inner_size([760.0, 600.0]),
        ..Default::default()
    };

    eframe::run_native(
        "Asterion",
        options,
        Box::new(|_cc| Ok(Box::<AsterionApp>::default())),
    )
}
