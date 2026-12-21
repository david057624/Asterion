mod boot;
mod devices;
mod firmware;

use devices::{DeviceProfile, PROFILES};
use boot::{launch_ios16_5, launch_open_kernel};
use eframe::egui;
use firmware::{inspect_ipsw, FirmwareInfo};
use std::{fs, path::PathBuf, sync::mpsc::{self, Receiver, Sender}, thread};

#[derive(Clone, Debug)]
struct FirmwareRelease { version: String, build: String, url: String, signed: bool }
enum WorkerMessage { Catalog(Result<Vec<FirmwareRelease>, String>), Downloaded(Result<(PathBuf, FirmwareInfo), String>) }
struct AsterionApp {
    selected_device: usize,
    firmware_path: Option<PathBuf>,
    firmware: Option<FirmwareInfo>,
    firmware_versions: Vec<FirmwareRelease>,
    selected_version: usize,
    catalog_loading: bool,
    download_loading: bool,
    messages: Receiver<WorkerMessage>,
    sender: Sender<WorkerMessage>,
    status: String,
    error: Option<String>,
}

impl Default for AsterionApp {
    fn default() -> Self {
        let (sender, messages) = mpsc::channel();
        let mut app = Self {
            selected_device: 0, firmware_path: None, firmware: None,
            firmware_versions: Vec::new(), selected_version: 0,
            catalog_loading: false, download_loading: false,
            messages, sender, status: "Loading firmware catalogue…".into(), error: None,
        };
        app.refresh_catalog();
        app
    }
}
impl AsterionApp {
    fn refresh_catalog(&mut self) {
        let identifier = PROFILES[self.selected_device].identifier.to_owned();
        let sender = self.sender.clone();
        self.catalog_loading = true;
        self.error = None;
        self.status = format!("Checking firmware versions for {identifier}…");
        thread::spawn(move || {
            let result = (|| -> anyhow::Result<Vec<FirmwareRelease>> {
                let endpoint = format!("https://api.ipsw.me/v4/device/{identifier}?type=ipsw");
                let payload: serde_json::Value = reqwest::blocking::get(endpoint)?.error_for_status()?.json()?;
                let entries = payload["firmwares"].as_array()
                    .ok_or_else(|| anyhow::anyhow!("Firmware catalogue returned no firmware list"))?;
                let mut releases = Vec::new();
                for entry in entries {
                    let (Some(version), Some(build), Some(url)) =
                        (entry["version"].as_str(), entry["buildid"].as_str(), entry["url"].as_str()) else { continue };
                    releases.push(FirmwareRelease { version: version.into(), build: build.into(), url: url.into(), signed: entry["signed"].as_bool().unwrap_or(false) });
                }
                releases.sort_by(|a, b| {
                    let parse = |v: &str| v.split('.').map(|p| p.parse::<u32>().unwrap_or(0)).collect::<Vec<_>>();
                    parse(&b.version).cmp(&parse(&a.version))
                });
                Ok(releases)
            })().map_err(|e| format!("{e:#}"));
            let _ = sender.send(WorkerMessage::Catalog(result));
        });
    }

    fn download_selected(&mut self) {
        let Some(release) = self.firmware_versions.get(self.selected_version).cloned() else { return };
        let profile = PROFILES[self.selected_device];
        let sender = self.sender.clone();
        self.download_loading = true;
        self.error = None;
        self.status = format!("Downloading iOS {} ({})…", release.version, release.build);
        thread::spawn(move || {
            let result = (|| -> anyhow::Result<(PathBuf, FirmwareInfo)> {
                let root = std::env::var_os("LOCALAPPDATA").or_else(|| std::env::var_os("HOME"))
                    .map(PathBuf::from).unwrap_or_else(std::env::temp_dir).join("Asterion").join("Firmware");
                fs::create_dir_all(&root)?;
                let path = root.join(format!("{}_{}_{}_Restore.ipsw", profile.identifier, release.version, release.build));
                if !path.exists() {
                    let mut response = reqwest::blocking::get(&release.url)?.error_for_status()?;
                    let mut file = fs::File::create(&path)?;
                    response.copy_to(&mut file)?;
                }
                let info = inspect_ipsw(&path)?;
                Ok((path, info))
            })().map_err(|e| format!("{e:#}"));
            let _ = sender.send(WorkerMessage::Downloaded(result));
        });
    }

    fn process_worker_messages(&mut self, ctx: &egui::Context) {
        while let Ok(message) = self.messages.try_recv() {
            match message {
                WorkerMessage::Catalog(result) => {
                    self.catalog_loading = false;
                    match result {
                        Ok(releases) => { self.firmware_versions = releases; self.selected_version = 0; self.status = format!("Found {} firmware versions", self.firmware_versions.len()); }
                        Err(error) => { self.error = Some(format!("Could not load firmware catalogue: {error}")); self.status = "Firmware catalogue unavailable".into(); }
                    }
                }
                WorkerMessage::Downloaded(result) => {
                    self.download_loading = false;
                    match result {
                        Ok((path, info)) => { self.firmware_path = Some(path); self.firmware = Some(info); self.status = "Firmware downloaded and manifest inspected".into(); }
                        Err(error) => { self.error = Some(format!("Firmware download/inspection failed: {error}")); self.status = "Firmware acquisition failed".into(); }
                    }
                }
            }
        }
        ctx.request_repaint_after(std::time::Duration::from_millis(250));
    }
}
fn jailbreak_status(identifier: &str, version: &str) -> (&'static str, &'static str) {
    let n = version.split('.').map(|p| p.parse::<u32>().unwrap_or(0)).collect::<Vec<_>>();
    let (major, minor, patch) = (n.first().copied().unwrap_or(0), n.get(1).copied().unwrap_or(0), n.get(2).copied().unwrap_or(0));
    let le = |a,b,c| (major,minor,patch) <= (a,b,c);
    let available = match identifier {
        "iPhone9,1" => major == 15 && le(15,8,8),
        "iPhone10,3" => (major == 15 && le(15,8,8)) || (major == 16 && le(16,7,16)),
        "iPhone12,1" => ((major >= 15 && major <= 18) && le(18,7,1)) || (major == 26 && le(26,0,1)),
        "iPhone13,2" | "iPhone14,5" => major >= 15 && major <= 17 && le(17,3,1),
        "iPhone14,7" => major >= 16 && major <= 17 && le(17,3,1),
        "iPhone15,4" => major == 17 && le(17,3,1),
        "iPhone17,3" => false,
        _ => false,
    };
    if available {
        let tool = if identifier == "iPhone9,1" || identifier == "iPhone10,3" { "palera1n" } else { "Dopamine 3" };
        ("Jailbreak available", tool)
    } else { ("No public jailbreak listed", "—") }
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
        self.process_worker_messages(ctx);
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
                    ui.label(egui::RichText::new("Select a phone and iOS version, then prepare its firmware.")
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
                                let response = egui::ComboBox::from_id_salt("device_picker")
                                    .width(210.0)
                                    .selected_text(format!("{}  ·  {}", PROFILES[self.selected_device].name, PROFILES[self.selected_device].soc))
                                    .show_ui(ui, |ui| {
                                        for (index, profile) in PROFILES.iter().enumerate() {
                                            ui.selectable_value(&mut self.selected_device, index, format!("{}  ·  {}", profile.name, profile.soc));
                                        }
                                    });
                                if response.response.changed() {
                                    self.firmware = None; self.firmware_path = None;
                                    self.firmware_versions.clear(); self.selected_version = 0;
                                    self.refresh_catalog();
                                }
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

                    let profile: &DeviceProfile = &PROFILES[self.selected_device];
                    ui.add_space(16.0);
                    ui.add_space(16.0);
                    ui.group(|ui| {
                        ui.set_min_width(ui.available_width());
                        ui.horizontal(|ui| {
                            ui.vertical(|ui| {
                                ui.heading(egui::RichText::new("iOS version").size(18.0).strong());
                                ui.label(egui::RichText::new("Choose a version for this phone. Asterion retrieves its IPSW automatically.")
                                    .size(11.0).color(egui::Color32::from_rgb(150, 150, 158)));
                            });
                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                if ui.add_enabled(!self.catalog_loading, egui::Button::new("↻ Refresh")).clicked() { self.refresh_catalog(); }
                            });
                        });
                        ui.add_space(10.0);
                        if self.catalog_loading {
                            ui.horizontal(|ui| { ui.spinner(); ui.label("Loading available iOS versions…"); });
                        } else if self.firmware_versions.is_empty() {
                            ui.label("No versions loaded. Check your connection and refresh.");
                        } else {
                            let selected = self.firmware_versions.get(self.selected_version);
                            egui::ComboBox::from_id_salt("ios_version_picker")
                                .width(ui.available_width().min(360.0))
                                .selected_text(selected.map(|r| format!("iOS {} · {}", r.version, if r.signed { "Signed" } else { "Unsigned" })).unwrap_or_else(|| "Select iOS version".into()))
                                .show_ui(ui, |ui| {
                                    for (index, release) in self.firmware_versions.iter().enumerate() {
                                        let (status, _) = jailbreak_status(profile.identifier, &release.version);
                                        let label = format!("iOS {} · {} · {}", release.version, if release.signed { "Signed" } else { "Unsigned" }, if status == "Jailbreak available" { "Jailbreakable" } else { "No public jailbreak" });
                                        ui.selectable_value(&mut self.selected_version, index, label);
                                    }
                                });
                            if let Some(release) = self.firmware_versions.get(self.selected_version) {
                                let (status, tool) = jailbreak_status(profile.identifier, &release.version);
                                ui.add_space(7.0);
                                ui.horizontal_wrapped(|ui| {
                                    ui.label(egui::RichText::new(status).strong().color(if status == "Jailbreak available" { egui::Color32::from_rgb(155,195,165) } else { egui::Color32::from_rgb(190,165,135) }));
                                    if status == "Jailbreak available" { ui.label(format!("· {tool}")); }
                                    ui.label(format!("· {}", if release.signed { "Currently signed" } else { "Unsigned" }));
                                });
                                ui.add_space(7.0);
                                if ui.add_enabled(!self.download_loading, egui::Button::new(if self.download_loading { "Downloading firmware…" } else { "↓ Download and prepare firmware" })).clicked() {
                                    self.download_selected();
                                }
                                ui.label(egui::RichText::new("Firmware is saved in Asterion app data. Downloading and inspecting it does not yet boot iOS.")
                                    .size(10.0).color(egui::Color32::from_rgb(135,135,143)));
                            }
                        }
                        if let Some(info) = &self.firmware {
                            ui.separator();
                            ui.label(egui::RichText::new(format!("Prepared iOS {} · build {}", info.version.as_deref().unwrap_or("Unknown"), info.build.as_deref().unwrap_or("Unknown"))).strong());
                            if let Some(path) = &self.firmware_path { ui.label(egui::RichText::new(path.display().to_string()).size(10.0)); }
                            let compatible = info.product_types.iter().any(|p| p == profile.identifier);
                            ui.label(if compatible { "Target device identifier matches" } else { "Warning: target identifier not found in manifest" });
                            ui.label(format!("{} build identities · {} manifest components", info.identity_count, info.components.len()));
                            egui::CollapsingHeader::new("View manifest components").show(ui, |ui| {
                                for component in &info.components {
                                    ui.horizontal(|ui| { ui.label(egui::RichText::new(&component.name).strong()); ui.label(component.path.as_deref().unwrap_or("Path unavailable")); });
                                }
                            });
                        }
                    });

                    ui.add_space(18.0);
                    ui.heading(egui::RichText::new("Jailbreak compatibility").size(18.0).strong());
                    if let Some(release) = self.firmware_versions.get(self.selected_version) {
                        let (status, tool) = jailbreak_status(profile.identifier, &release.version);
                        ui.label(format!("iOS {} · {} · {}", release.version, status, tool));
                    } else { ui.label("Select an iOS version to check its jailbreak status."); }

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
                        ui.label(egui::RichText::new("HakiOS · QEMU ARM64").strong());
                        ui.label(egui::RichText::new("Runs through WSL 2. The first launch installs Linux build dependencies and prepares the open-kernel test.")
                            .size(11.0).color(egui::Color32::from_rgb(150, 150, 158)));
                        ui.add_space(8.0);
                        if ui.button("Build and boot open-kernel test").clicked() {
                            match launch_open_kernel() {
                                Ok(()) => { self.status = "HakiOS open-kernel build launched in WSL 2".into(); self.error = None; }
                                Err(error) => { self.error = Some(format!("{error:#}")); }
                            }
                        }
                        let is_hakios_target = profile.identifier == "iPhone10,3"
                            && self.firmware_versions.get(self.selected_version)
                                .map(|r| r.version == "16.5" && r.build == "20F66").unwrap_or(false);
                        let can_boot_ios = is_hakios_target && self.firmware_path.is_some();
                        ui.add_space(6.0);
                        if ui.add_enabled(can_boot_ios, egui::Button::new("Prepare and boot iOS 16.5 in QEMU")).clicked() {
                            if let Some(path) = self.firmware_path.clone() {
                                match launch_ios16_5(&path) {
                                    Ok(()) => { self.status = "iOS 16.5 preparation and QEMU boot launched in WSL 2".into(); self.error = None; }
                                    Err(error) => { self.error = Some(format!("{error:#}")); }
                                }
                            }
                        }
                        if !can_boot_ios {
                            ui.label(egui::RichText::new("Requires iPhone X (iPhone10,3), iOS 16.5 build 20F66, and its IPSW downloaded above.")
                                .size(10.0).color(egui::Color32::from_rgb(145, 145, 153)));
                        }
                        ui.label(egui::RichText::new("The open-kernel test does not boot iOS. The iOS path uses HakiOS's experimental Darwin 16.5 port; not all iPhone hardware or services are emulated.")
                            .size(10.0).color(egui::Color32::from_rgb(145, 145, 153)));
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
