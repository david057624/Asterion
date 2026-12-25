mod apple_hardware;

use anyhow::Context;
mod d22_runtime;
mod devices;
mod firmware;
mod instances;
mod updater;

use d22_runtime::ProbeMode;
use devices::PROFILES;
use eframe::egui;
use firmware::{inspect_ipsw, FirmwareInfo};
use instances::{create_instance, load_instances, save_instance, Instance};
use std::{
    fs,
    io::Read,
    path::PathBuf,
    process::Command,
    sync::mpsc::{self, Receiver, Sender},
    thread,
    time::Duration,
};
use updater::UpdateInfo;

#[derive(Clone, Debug)]
struct FirmwareRelease {
    version: String,
    build: String,
    url: String,
    signed: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Page {
    Overview,
    Instances,
    NewInstance,
    Tools,
    Updates,
}

enum WorkerMessage {
    Catalog(Result<Vec<FirmwareRelease>, String>),
    Downloaded(Result<(PathBuf, FirmwareInfo, FirmwareRelease), String>),
    InstanceCreated(Result<Instance, String>),
    UpdateChecked(Result<Option<UpdateInfo>, String>),
    UpdateInstallFailed(String),
    ProbeStarted(String, Result<d22_runtime::ProbeSession, String>),
    ProbeStopResult(Result<String, String>),
}

struct AsterionApp {
    page: Page,
    selected_device: usize,
    firmware_versions: Vec<FirmwareRelease>,
    selected_version: usize,
    show_unsigned: bool,
    catalog_loading: bool,
    download_loading: bool,
    creating_instance: bool,
    booting_instance: Option<String>,
    active_probe: Option<d22_runtime::ProbeSession>,
    preview_texture: Option<egui::TextureHandle>,
    preview_frame_id: Option<u64>,
    preview_detail: String,
    stopping_probe: bool,
    firmware_path: Option<PathBuf>,
    firmware: Option<FirmwareInfo>,
    prepared_release: Option<FirmwareRelease>,
    instance_name: String,
    instances: Vec<Instance>,
    selected_instance: Option<String>,
    update_checking: bool,
    update_available: Option<UpdateInfo>,
    update_message: String,
    messages: Receiver<WorkerMessage>,
    sender: Sender<WorkerMessage>,
    status: String,
    error: Option<String>,
    install_message: String,
}

impl Default for AsterionApp {
    fn default() -> Self {
        let (sender, messages) = mpsc::channel();
        let instances = load_instances().unwrap_or_default();
        let mut app = Self {
            page: Page::Overview,
            selected_device: 1,
            firmware_versions: Vec::new(),
            selected_version: 0,
            show_unsigned: true,
            catalog_loading: false,
            download_loading: false,
            creating_instance: false,
            booting_instance: None,
            active_probe: None,
            preview_texture: None,
            preview_frame_id: None,
            preview_detail: String::new(),
            stopping_probe: false,
            firmware_path: None,
            firmware: None,
            prepared_release: None,
            instance_name: String::new(),
            instances,
            selected_instance: None,
            update_checking: false,
            update_available: None,
            update_message: "Checking for updates…".into(),
            messages,
            sender,
            status: "Asterion ready".into(),
            error: None,
            install_message: "Select an instance to stage an IPA or inspect jailbreak options.".into(),
        };
        app.refresh_catalog();
        app.check_for_updates();
        app
    }
}

impl AsterionApp {
    fn refresh_catalog(&mut self) {
        let identifier = PROFILES[self.selected_device].identifier.to_owned();
        let sender = self.sender.clone();
        self.catalog_loading = true;
        self.error = None;
        self.status = format!("Checking firmware catalogue for {identifier}…");
        thread::spawn(move || {
            let result = (|| -> anyhow::Result<Vec<FirmwareRelease>> {
                let endpoint = format!("https://api.ipsw.me/v4/device/{identifier}?type=ipsw");
                let payload: serde_json::Value = reqwest::blocking::get(endpoint)?
                    .error_for_status()?
                    .json()?;
                let entries = payload["firmwares"].as_array()
                    .ok_or_else(|| anyhow::anyhow!("Firmware catalogue returned no firmware list"))?;
                let mut releases = Vec::new();
                for entry in entries {
                    let (Some(version), Some(build), Some(url)) = (
                        entry["version"].as_str(),
                        entry["buildid"].as_str(),
                        entry["url"].as_str(),
                    ) else {
                        continue;
                    };
                    releases.push(FirmwareRelease {
                        version: version.to_owned(),
                        build: build.to_owned(),
                        url: url.to_owned(),
                        signed: entry["signed"].as_bool().unwrap_or(false),
                    });
                }
                releases.sort_by(|a, b| version_parts(&b.version).cmp(&version_parts(&a.version)));
                Ok(releases)
            })().map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::Catalog(result));
        });
    }

    fn select_boot_profile(&mut self) {
        let Some(index) = PROFILES.iter().position(|profile| profile.identifier == "iPhone10,3") else {
            return;
        };

        let changed = self.selected_device != index;
        self.selected_device = index;
        self.firmware = None;
        self.firmware_path = None;
        self.prepared_release = None;

        if changed {
            self.firmware_versions.clear();
            self.selected_version = 0;
            self.refresh_catalog();
        } else if !self.catalog_loading {
            if let Some(release_index) = self.firmware_versions.iter()
                .position(|release| release.version == "16.5" && release.build == "20F66")
            {
                self.selected_version = release_index;
            } else if self.firmware_versions.is_empty() {
                self.refresh_catalog();
            }
        }
    }

    fn download_selected(&mut self) {
        let Some(release) = self.firmware_versions.get(self.selected_version).cloned() else {
            return;
        };
        let profile = PROFILES[self.selected_device];
        let sender = self.sender.clone();
        self.download_loading = true;
        self.error = None;
        self.status = format!("Downloading iOS {} ({})…", release.version, release.build);
        thread::spawn(move || {
            let result = (|| -> anyhow::Result<(PathBuf, FirmwareInfo, FirmwareRelease)> {
                let root = instances::app_data_dir().join("Firmware");
                fs::create_dir_all(&root)?;
                let path = root.join(format!(
                    "{}_{}_{}_Restore.ipsw",
                    profile.identifier, release.version, release.build
                ));
                if !path.is_file() {
                    let temporary = path.with_extension("ipsw.download");
                    let mut response = reqwest::blocking::get(&release.url)?.error_for_status()?;
                    let mut file = fs::File::create(&temporary)?;
                    response.copy_to(&mut file)?;
                    file.sync_all()?;
                    fs::rename(&temporary, &path)?;
                }

                let info = inspect_ipsw(&path)?;
                anyhow::ensure!(
                    info.version.as_deref() == Some(release.version.as_str())
                        && info.build.as_deref() == Some(release.build.as_str()),
                    "Downloaded IPSW does not match the selected version and build."
                );
                anyhow::ensure!(
                    info.product_types.iter().any(|product| product == profile.identifier),
                    "Downloaded IPSW does not contain the selected device identity."
                );
                Ok((path, info, release))
            })().map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::Downloaded(result));
        });
    }

    fn create_current_instance(&mut self) {
        let (Some(path), Some(release), Some(_info)) = (
            self.firmware_path.clone(),
            self.prepared_release.clone(),
            self.firmware.as_ref(),
        ) else {
            return;
        };

        let profile = PROFILES[self.selected_device];
        let name = self.instance_name.clone();
        let sender = self.sender.clone();
        self.creating_instance = true;
        self.error = None;
        self.status = "Creating the instance folder and saving its firmware…".into();

        thread::spawn(move || {
            let result = create_instance(
                &name,
                profile.name,
                profile.identifier,
                profile.soc,
                &release.version,
                &release.build,
                release.signed,
                &path,
            ).map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::InstanceCreated(result));
        });
    }

    fn start_instance_boot(&mut self, instance: Instance, mode: ProbeMode) {
        // The only enabled action is a separately labeled virtual restore
        // diagnostic. Never claim ordinary/signed iOS or a home screen boot.
        if self.booting_instance.is_some() || self.active_probe.is_some() || self.stopping_probe {
            return;
        }
        self.booting_instance = Some(instance.id.clone());
        self.preview_texture = None;
        self.preview_frame_id = None;
        self.preview_detail.clear();
        self.status = "Starting WSL2 restore diagnostic…".into();
        self.error = None;
        let sender = self.sender.clone();
        thread::spawn(move || {
            let id = instance.id.clone();
            let result = d22_runtime::start(instance, mode).map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::ProbeStarted(id, result));
        });
    }

    fn stop_instance_probe(&mut self, instance: Instance) {
        if self.stopping_probe || self.booting_instance.is_some() { return; }
        self.stopping_probe = true;
        let sender = self.sender.clone();
        thread::spawn(move || {
            let result = d22_runtime::stop(&instance).map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::ProbeStopResult(result));
        });
    }

    fn poll_instance_probe(&mut self) {
        // Track our actual WSL child, not a legacy TCP HMP port which may
        // belong to another process and cannot prove a guest booted.
        let Some(probe) = self.active_probe.as_mut() else { return; };
        let id = probe.instance_id.clone();
        let host_log = probe.host_log.clone();
        let evidence = probe.restore_evidence().unwrap_or("no recorded restore milestone");
        match probe.try_wait() {
            Ok(Some(status)) => {
                self.active_probe = None;
                let detail = format!("Restore diagnostic exited ({status}); {evidence}; no normal iOS boot certification.");
                self.status = detail.clone();
                if let Some(item) = self.instances.iter_mut().find(|item| item.id == id) {
                    item.boot_status = detail;
                    let _ = save_instance(item);
                }
                if !status.success() {
                    self.error = Some(format!("Diagnostic process ended: see {} and d22-status.json in the instance Logs folder.", host_log.display()));
                }
            }
            Ok(None) => {
                if let Some(label) = probe.state_label() {
                    if let Some(item) = self.instances.iter_mut().find(|item| item.id == id) {
                        // Keep transient state in the UI; persisted exit status
                        // is not confused with a live process after restart.
                        item.boot_status = label;
                    }
                }
            }
            Err(error) => self.error = Some(format!("Could not poll diagnostic process: {error:#}")),
        }
    }

    fn poll_probe_preview(&mut self, ctx: &egui::Context) {
        let Some(probe) = self.active_probe.as_ref().filter(|probe| probe.mode.has_preview()) else {
            self.preview_texture = None;
            self.preview_frame_id = None;
            self.preview_detail.clear();
            return;
        };
        match probe.preview_update(self.preview_frame_id) {
            Ok(Some(update)) => {
                self.preview_detail = update.detail;
                if !update.live {
                    self.preview_texture = None;
                    self.preview_frame_id = None;
                }
                if let Some(frame) = update.frame {
                    // Only validated exact QEMU guest RGB screenshot bytes;
                    // no generated graphics, simulated phone UI or input.
                    let image = egui::ColorImage::from_rgb(
                        [d22_runtime::PREVIEW_WIDTH, d22_runtime::PREVIEW_HEIGHT], &frame.rgb);
                    if let Some(texture) = self.preview_texture.as_mut() {
                        texture.set(image, egui::TextureOptions::LINEAR);
                    } else {
                        self.preview_texture = Some(ctx.load_texture("d22-actual-bootfb", image, egui::TextureOptions::LINEAR));
                    }
                    self.preview_frame_id = Some(frame.id);
                }
            }
            Ok(None) => {},
            Err(error) => {
                self.preview_texture = None;
                self.preview_frame_id = None;
                self.preview_detail = format!("Boot framebuffer preview unavailable: {error:#}");
            }
        }
    }

    fn probe_controls(&mut self, ui: &mut egui::Ui, instance: &Instance, allow_stop: bool) {
        if !d22_runtime::supported(instance) {
            ui.add_enabled(false, egui::Button::new("D22 diagnostic unavailable"));
            return;
        }
        if !d22_runtime::runtime_present() {
            ui.add_enabled(false, egui::Button::new("D22 runtime missing/mismatched"));
            return;
        }
        let active = self.active_probe.as_ref().is_some_and(|probe| probe.instance_id == instance.id);
        let preparing = self.booting_instance.as_deref() == Some(instance.id.as_str());
        let enabled = self.active_probe.is_none() && self.booting_instance.is_none() && !self.stopping_probe;
        let label = if preparing { "Starting probe…" } else if active { "Diagnostic running" } else { "Run virtual restore probe" };
        if ui.add_enabled(enabled, egui::Button::new(label)).clicked() {
            self.selected_instance = Some(instance.id.clone());
            self.start_instance_boot(instance.clone(), ProbeMode::Serial);
        }
        if allow_stop && ui.add_enabled(enabled, egui::Button::new("Run virtual probe + XNU boot text"))
            .on_hover_text("View the kernel's own text console. Use the serial probe for milestone logs.").clicked() {
            self.start_instance_boot(instance.clone(), ProbeMode::BootText);
        }
        if allow_stop && ui.add_enabled(enabled, egui::Button::new("Run virtual probe + boot framebuffer preview")).clicked() {
            self.start_instance_boot(instance.clone(), ProbeMode::Framebuffer);
        }
        // Also allow stopping a previously launched diagnostic after GUI
        // restart. The WSL helper authenticates its own PID and instance ID.
        if allow_stop && self.booting_instance.is_none() &&
            (active || self.active_probe.is_none()) &&
            ui.add_enabled(!self.stopping_probe, egui::Button::new("Stop diagnostic")).clicked() {
            self.stop_instance_probe(instance.clone());
        }
        if allow_stop && ui.button("Open diagnostic logs").clicked() {
            open_path(&instance.root_dir().join("Logs"));
        }
    }

    fn check_for_updates(&mut self) {
        self.update_checking = true;
        self.update_message = "Checking GitHub for a published release…".into();
        let sender = self.sender.clone();
        thread::spawn(move || {
            let result = updater::check_for_update(env!("CARGO_PKG_VERSION"))
                .map_err(|error| format!("{error:#}"));
            let _ = sender.send(WorkerMessage::UpdateChecked(result));
        });
    }

    fn process_worker_messages(&mut self, ctx: &egui::Context) {
        while let Ok(message) = self.messages.try_recv() {
            match message {
                WorkerMessage::Catalog(result) => {
                    self.catalog_loading = false;
                    match result {
                        Ok(releases) => {
                            self.firmware_versions = releases;
                            self.selected_version = if PROFILES[self.selected_device].identifier == "iPhone10,3" {
                                self.firmware_versions.iter()
                                    .position(|release| release.version == "16.5" && release.build == "20F66")
                                    .unwrap_or(0)
                            } else {
                                0
                            };
                            self.status = format!("Loaded {} firmware versions", self.firmware_versions.len());
                        }
                        Err(error) => {
                            self.error = Some(format!("Firmware catalogue failed: {error}"));
                            self.status = "Firmware catalogue unavailable".into();
                        }
                    }
                }
                WorkerMessage::Downloaded(result) => {
                    self.download_loading = false;
                    match result {
                        Ok((path, info, release)) => {
                            self.firmware_path = Some(path);
                            self.firmware = Some(info);
                            self.prepared_release = Some(release);
                            self.status = "Firmware downloaded and manifest verified".into();
                            self.error = None;
                        }
                        Err(error) => {
                            self.error = Some(format!("Firmware download/inspection failed: {error}"));
                            self.status = "Firmware preparation failed".into();
                        }
                    }
                }
                WorkerMessage::InstanceCreated(result) => {
                    self.creating_instance = false;
                    match result {
                        Ok(instance) => {
                            self.status = format!("Instance '{}' created", instance.name);
                            self.selected_instance = Some(instance.id.clone());
                            self.instances.insert(0, instance);
                            self.page = Page::Instances;
                            self.instance_name.clear();
                            self.error = None;
                        }
                        Err(error) => {
                            self.error = Some(format!("Could not create instance: {error}"));
                            self.status = "Instance creation failed".into();
                        }
                    }
                }
                WorkerMessage::UpdateChecked(result) => {
                    self.update_checking = false;
                    match result {
                        Ok(Some(update)) => {
                            self.update_message = format!("Version {} is available", update.version);
                            self.update_available = Some(update);
                        }
                        Ok(None) => {
                            self.update_message = "No newer published installer is available.".into();
                            self.update_available = None;
                        }
                        Err(error) => {
                            self.update_message = format!("Update check failed: {error}");
                            self.update_available = None;
                        }
                    }
                }
                WorkerMessage::ProbeStarted(id, result) => {
                    self.booting_instance = None;
                    match result {
                        Ok(probe) => {
                            self.status = "WSL diagnostic process started; normal iOS not verified".into();
                            if let Some(item) = self.instances.iter_mut().find(|item| item.id == id) {
                                item.boot_status = self.status.clone();
                            }
                            self.active_probe = Some(probe);
                        }
                        Err(error) => {
                            self.status = "D22 diagnostic could not start".into();
                            if let Some(item) = self.instances.iter_mut().find(|item| item.id == id) {
                                item.boot_status = self.status.clone();
                                let _ = save_instance(item);
                            }
                            self.error = Some(error);
                        }
                    }
                }
                WorkerMessage::ProbeStopResult(result) => {
                    self.stopping_probe = false;
                    match result {
                        Ok(detail) => self.status = detail,
                        Err(error) => self.error = Some(error),
                    }
                }
                WorkerMessage::UpdateInstallFailed(error) => {
                    self.update_message = format!("Update installation failed: {error}");
                    self.status = "Updater could not install the update".into();
                }
            }
        }
        self.poll_instance_probe();
        self.poll_probe_preview(ctx);
        ctx.request_repaint_after(Duration::from_millis(250));
    }

    fn render_overview(&mut self, ui: &mut egui::Ui) {
        section_title(ui, "Workspace / Overview", "Your iOS workspace");
        ui.label(muted("Manage firmware, saved virtual devices and experimental boot sessions."));
        ui.add_space(18.0);

        ui.columns(3, |columns| {
            metric_card(&mut columns[0], "SAVED INSTANCES", &self.instances.len().to_string(), "Persistent device profiles");
            metric_card(&mut columns[1], "BOOT TARGETS", "1", "D22 · iPhone X · iOS 16.5");
            metric_card(&mut columns[2], "APP VERSION", env!("CARGO_PKG_VERSION"), "Windows x64 · experimental");
        });

        ui.add_space(18.0);
        card(ui, |ui| {
            ui.horizontal(|ui| {
                asterion_mark(ui, 42.0);
                ui.vertical(|ui| {
                    ui.heading(egui::RichText::new("Asterion").size(19.0).strong());
                    ui.label(muted("Firmware research and experimental iOS virtualization."));
                });
            });
            ui.separator();
            ui.label("Create an instance by selecting an iPhone profile and downloading its IPSW. Asterion stores each instance separately, including its firmware, system images, logs and tool workspace.");
            ui.add_space(8.0);
            if ui.button("＋  Create an instance").clicked() {
                self.page = Page::NewInstance;
            }
            if ui.button("▶  Create D22 diagnostic instance").clicked() {
                self.select_boot_profile();
                self.page = Page::NewInstance;
            }
        });

        ui.add_space(14.0);
        ui.horizontal(|ui| {
            ui.heading(egui::RichText::new("Recent instances").size(17.0).strong());
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.small_button("View all").clicked() {
                    self.page = Page::Instances;
                }
            });
        });
        if self.instances.is_empty() {
            card(ui, |ui| {
                ui.label(muted("No instances have been created yet."));
                ui.label("Your first instance will appear here after its firmware has been downloaded and prepared.");
            });
        } else {
            for instance in self.instances.iter().take(3) {
                instance_summary(ui, instance);
            }
        }

        ui.add_space(14.0);
        card(ui, |ui| {
            ui.label(egui::RichText::new("Current emulation support").strong());
            ui.label("The experimental D22 restore diagnostic targets iPhone X iOS 16.5 build 20F66 through WSL2 and QEMU. An installed-system boot and guest display have not been verified.");
        });
    }

    fn render_new_instance(&mut self, ui: &mut egui::Ui) {
        section_title(ui, "Configuration / New instance", "Create a device instance");
        ui.label(muted("Choose a virtual device and firmware. Unsigned IPSWs are downloadable too."));
        ui.add_space(16.0);

        card(ui, |ui| {
            ui.label(eyebrow("DEVICE PROFILE"));
            let device_changed = egui::ComboBox::from_id_salt("device_picker")
                .width(ui.available_width().min(470.0))
                .selected_text(format!(
                    "{}  ·  {}  ·  {}",
                    PROFILES[self.selected_device].name,
                    PROFILES[self.selected_device].identifier,
                    PROFILES[self.selected_device].soc
                ))
                .show_ui(ui, |ui| {
                    for (index, profile) in PROFILES.iter().enumerate() {
                        ui.selectable_value(
                            &mut self.selected_device,
                            index,
                            format!("{}  ·  {}  ·  {}", profile.name, profile.identifier, profile.soc),
                        );
                    }
                })
                .response
                .changed();

            if device_changed {
                self.firmware = None;
                self.firmware_path = None;
                self.prepared_release = None;
                self.firmware_versions.clear();
                self.selected_version = 0;
                self.refresh_catalog();
            }

            ui.horizontal_wrapped(|ui| {
                if ui.button("Use D22 diagnostic profile").clicked() {
                    self.select_boot_profile();
                }
                ui.label(muted("iPhone X · iOS 16.5 · build 20F66"));
            });

            if ui.button("↻  Refresh firmware list").clicked() && !self.catalog_loading {
                self.firmware = None;
                self.firmware_path = None;
                self.prepared_release = None;
                self.refresh_catalog();
            }
            ui.add_space(6.0);
            ui.checkbox(&mut self.show_unsigned, "Include unsigned firmware versions");
            ui.label(muted("Apple signing status affects physical-device restores. It does not, by itself, prevent downloading or running a compatible IPSW in an emulator."));
        });

        ui.add_space(12.0);
        card(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading(egui::RichText::new("Firmware library").size(17.0).strong());
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if self.catalog_loading {
                        ui.spinner();
                    } else {
                        ui.label(muted(format!("{} versions", self.visible_release_count())));
                    }
                });
            });
            if self.catalog_loading {
                ui.label("Retrieving firmware versions from IPSW.me…");
            } else if self.firmware_versions.is_empty() {
                ui.label("No firmware versions are loaded. Check your connection and refresh.");
            } else {
                let options = self.firmware_versions.iter().enumerate()
                    .filter(|(_, release)| self.show_unsigned || release.signed)
                    .map(|(index, release)| (index, release))
                    .collect::<Vec<_>>();
                if options.is_empty() {
                    ui.label("No signed versions are listed. Enable unsigned firmware to see all downloadable IPSWs.");
                } else {
                    let selected_label = self.firmware_versions.get(self.selected_version)
                        .filter(|release| self.show_unsigned || release.signed)
                        .map(|release| format!(
                            "iOS {} · {} · build {}",
                            release.version,
                            if release.signed { "SIGNED" } else { "UNSIGNED" },
                            release.build
                        ))
                        .unwrap_or_else(|| "Select an iOS version".into());
                    egui::ComboBox::from_id_salt("firmware_picker")
                        .width(ui.available_width().min(520.0))
                        .selected_text(selected_label)
                        .show_ui(ui, |ui| {
                            for (index, release) in &options {
                                ui.selectable_value(
                                    &mut self.selected_version,
                                    *index,
                                    format!(
                                        "iOS {}  ·  {}  ·  {}",
                                        release.version,
                                        if release.signed { "Signed" } else { "Unsigned" },
                                        release.build
                                    ),
                                );
                            }
                        });

                    if let Some(release) = self.firmware_versions.get(self.selected_version).cloned()
                        .filter(|release| self.show_unsigned || release.signed)
                    {
                        ui.add_space(8.0);
                        ui.horizontal_wrapped(|ui| {
                            status_pill(ui, if release.signed { "APPLE SIGNED" } else { "UNSIGNED IPSW" }, !release.signed);
                            ui.label(muted(format!("Build {}", release.build)));
                        });
                        ui.label(muted(if release.signed {
                            "This firmware is currently listed as signed by Apple."
                        } else {
                            "This firmware is unsigned, but Asterion can still download and inspect it."
                        }));

                        let boot_supported = matches!(PROFILES[self.selected_device].identifier, "iPhone10,3" | "iPhone10,6")
                            && release.version == "16.5"
                            && release.build == "20F66";
                        ui.label(if boot_supported {
                            egui::RichText::new("Supported by the experimental D22 diagnostic profile; not a certified boot.")
                                .color(egui::Color32::from_rgb(150, 195, 165))
                        } else {
                            egui::RichText::new("Not currently supported by Asterion's integrated boot profile.")
                                .color(egui::Color32::from_rgb(194, 165, 133))
                        });
                        ui.add_space(8.0);
                        if ui.add_enabled(!self.download_loading, egui::Button::new(
                            if self.download_loading { "Downloading IPSW…" } else { "↓  Download and inspect firmware" }
                        )).clicked() {
                            self.download_selected();
                        }
                    }
                }
            }
        });

        if let (Some(info), Some(path), Some(release)) = (
            self.firmware.clone(),
            self.firmware_path.clone(),
            self.prepared_release.clone(),
        ) {
            ui.add_space(12.0);
            card(ui, |ui| {
                ui.label(eyebrow("PREPARED FIRMWARE"));
                ui.heading(format!("iOS {} · {}", release.version, release.build));
                ui.label(muted(format!("{} manifest components · {} build identities", info.components.len(), info.identity_count)));
                ui.label(muted(path.display().to_string()));
                ui.separator();
                ui.label("The IPSW archive and BuildManifest have been checked against the selected model.");
                ui.add_space(7.0);
                ui.label("INSTANCE NAME");
                ui.text_edit_singleline(&mut self.instance_name);
                if ui.add_enabled(
                    !self.creating_instance,
                    egui::Button::new(if self.creating_instance { "Creating instance…" } else { "Create instance" }),
                ).clicked() {
                    self.create_current_instance();
                }
                ui.label(muted("Asterion creates the instance folders only after you press Create instance."));
            });
        }
    }

    fn visible_release_count(&self) -> usize {
        self.firmware_versions.iter()
            .filter(|release| self.show_unsigned || release.signed)
            .count()
    }

    fn render_instances(&mut self, ui: &mut egui::Ui) {
        section_title(ui, "Workspace / Instances", "Saved instances");
        ui.label(muted("Each instance has its own firmware, system files, logs and tools folder."));
        ui.label(muted("The experimental restore diagnostic targets iPhone X iOS 16.5 build 20F66. No normal iOS userspace boot is verified; other instances remain firmware-only."));
        ui.add_space(12.0);

        ui.horizontal(|ui| {
            if ui.button("＋  New instance").clicked() {
                self.page = Page::NewInstance;
            }
            ui.label(muted(format!("{} saved", self.instances.len())));
        });

        if self.instances.is_empty() {
            card(ui, |ui| {
                ui.heading("Nothing here yet");
                ui.label("Create an instance to save a device configuration and its IPSW.");
            });
            return;
        }

        let instances = self.instances.clone();
        for instance in instances {
            let is_selected = self.selected_instance.as_deref() == Some(instance.id.as_str());
            card(ui, |ui| {
                ui.horizontal(|ui| {
                    asterion_mark(ui, 30.0);
                    ui.vertical(|ui| {
                        ui.label(egui::RichText::new(&instance.name).strong());
                        ui.label(muted(format!(
                            "{} · iOS {} ({})",
                            instance.product_type, instance.ios_version, instance.build
                        )));
                    });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        self.probe_controls(ui, &instance, false);
                        if ui.selectable_label(is_selected, "Details").clicked() {
                            self.selected_instance = Some(instance.id.clone());
                        }
                    });
                });
                ui.horizontal_wrapped(|ui| {
                    status_pill(ui, if instance.signed { "SIGNED" } else { "UNSIGNED" }, !instance.signed);
                    status_pill(ui, "NORMAL IOS BOOT NOT VERIFIED", true);
                    ui.label(muted(&instance.boot_status));
                });
            });
        }

        if let Some(instance) = self.instances.iter()
            .find(|instance| self.selected_instance.as_deref() == Some(instance.id.as_str()))
            .cloned()
        {
            ui.add_space(8.0);
            card(ui, |ui| {
                ui.label(eyebrow("INSTANCE DETAILS"));
                ui.heading(&instance.name);
                ui.label(muted(format!("Instance ID: {}", instance.id)));
                ui.label(muted(format!("Device: {} · {}", instance.device_name, instance.soc)));
                ui.label(muted(format!("Firmware: iOS {} · {}", instance.ios_version, instance.build)));
                ui.label(muted(format!("Folder: {}", instance.root_dir().display())));
                ui.horizontal_wrapped(|ui| {
                    if ui.button("Open instance folder").clicked() {
                        open_path(&instance.root_dir());
                    }
                    if ui.button("＋  Install IPA…").clicked() {
                        self.choose_ipa_and_stage(&instance);
                    }
                    if ui.button("Install jailbreak").clicked() {
                        if instance.product_type == "iPhone10,3" && instance.ios_version == "16.5" {
                            self.install_message = "palera1n is the relevant jailbreak for a physical A11 iPhone X on iOS 16.5, but it is a host-side bootrom exploit workflow, not an IPA. Asterion does not yet emulate the A11 BootROM, SEP or USB DFU path, so this instance cannot currently be jailbroken.".into();
                            open_url("https://docs.palera.in/");
                        } else {
                            self.install_message = format!("No jailbreak is verified for {} on iOS {} ({}). No incompatible payload was installed.", instance.product_type, instance.ios_version, instance.build);
                        }
                    }
                    self.probe_controls(ui, &instance, true);
                });
                if let Some(probe) = self.active_probe.as_ref()
                    .filter(|probe| probe.instance_id == instance.id && probe.mode.has_preview()) {
                    let text_mode = probe.mode == ProbeMode::BootText;
                    ui.separator();
                    ui.label(egui::RichText::new(if text_mode { "XNU BOOT TEXT · RESTORE DIAGNOSTIC" }
                        else { "ACTUAL GUEST RAM BOOT FRAMEBUFFER · DIAGNOSTIC ONLY" }).strong());
                    ui.label(muted(&self.preview_detail));
                    ui.label(muted("Private Unix-QMP snapshots, no touch or input. This is not a native display/DCP or SpringBoard boot."));
                    if text_mode {
                        ui.label(muted("Scroll to read the kernel console. Use the serial probe to record restore milestones."));
                    }
                    if let Some(texture) = &self.preview_texture {
                        if text_mode {
                            // Preserve legible console glyphs at the guest resolution.
                            egui::ScrollArea::both().id_salt("d22-boot-text").max_height(520.0).show(ui, |ui| {
                                ui.add(egui::Image::new((texture.id(), texture.size_vec2())));
                            });
                        } else {
                            let width = ui.available_width().min(340.0);
                            let height = width * d22_runtime::PREVIEW_HEIGHT as f32 / d22_runtime::PREVIEW_WIDTH as f32;
                            ui.add(egui::Image::new((texture.id(), egui::vec2(width, height))));
                        }
                    }
                }
                ui.label(muted("Virtual restore probe is experimental, uses a disposable development-only DT, and is not signed boot or normal iOS userspace. Read Windows-D22.txt for manual WSL2 prerequisites. Closing the GUI does not stop an existing probe; use Stop diagnostic."));
                ui.label(muted("Files: Firmware/firmware.ipsw · System/ · Logs/ · Tools/Incoming/ · instance.json"));
                ui.label(muted(&self.install_message));
            });
        }
    }

    fn choose_ipa_and_stage(&mut self, instance: &Instance) {
        #[cfg(windows)]
        {
            let script = r#"
Add-Type -AssemblyName System.Windows.Forms
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Title = 'Select an iOS application package'
$d.Filter = 'iOS application (*.ipa)|*.ipa'
$d.Multiselect = $false
if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::WriteLine($d.FileName) }
"#;
            let output = Command::new("powershell.exe")
                .args(["-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", script])
                .output();
            let path = match output {
                Ok(out) if out.status.success() => String::from_utf8_lossy(&out.stdout).trim().to_owned(),
                Ok(out) => {
                    self.install_message = format!("File picker failed: {}", String::from_utf8_lossy(&out.stderr).trim());
                    return;
                }
                Err(error) => {
                    self.install_message = format!("Could not open Windows file picker: {error}");
                    return;
                }
            };
            if path.is_empty() {
                self.install_message = "IPA selection cancelled.".into();
                return;
            }
            let source = PathBuf::from(path);
            let result = (|| -> anyhow::Result<PathBuf> {
                anyhow::ensure!(source.is_file(), "Selected IPA does not exist.");
                anyhow::ensure!(source.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case("ipa")), "Select an .ipa file.");
                let file = fs::File::open(&source)?;
                let mut archive = zip::ZipArchive::new(file).context("The IPA is not a valid ZIP archive")?;
                let plist_name = archive.file_names().find(|name| name.starts_with("Payload/") && name.ends_with(".app/Info.plist"))
                    .map(str::to_owned).ok_or_else(|| anyhow::anyhow!("No Payload/*.app/Info.plist found in this IPA."))?;
                let mut plist_file = archive.by_name(&plist_name)?;
                let mut plist_bytes = Vec::new();
                plist_file.read_to_end(&mut plist_bytes)?;
                let _: plist::Value = plist::Value::from_reader(std::io::Cursor::new(plist_bytes))
                    .context("Invalid app Info.plist")?;
                let incoming = instance.root_dir().join("Tools").join("Incoming");
                fs::create_dir_all(&incoming)?;
                let destination = incoming.join(source.file_name().ok_or_else(|| anyhow::anyhow!("Invalid IPA filename"))?);
                fs::copy(&source, &destination)?;
                Ok(destination)
            })();
            match result {
                Ok(destination) => {
                    self.install_message = format!("IPA validated and staged at {}. It is not installed yet: the current guest has no iOS app-installation service or signing pipeline.", destination.display());
                    self.status = "IPA staged; guest installation bridge required".into();
                    self.error = None;
                }
                Err(error) => {
                    self.install_message = format!("IPA preparation failed: {error:#}");
                    self.error = Some(self.install_message.clone());
                }
            }
        }
        #[cfg(not(windows))]
        {
            let _ = instance;
            self.install_message = "The IPA picker is available in the Windows build only.".into();
        }
    }

    fn render_tools(&mut self, ui: &mut egui::Ui) {
        section_title(ui, "Environment / Tools", "Signing and jailbreak tools");
        ui.label(muted("Tool compatibility is separate from whether a firmware IPSW can be downloaded."));
        ui.add_space(12.0);

        card(ui, |ui| {
            ui.heading("Virtual instance compatibility");
            status_pill(ui, "NOT AVAILABLE FOR D22 GUEST", true);
            ui.add_space(5.0);
            ui.label("The D22/T8015 machine is a partial Apple-hardware model. An installed iOS userspace boot has not been verified; BootROM, SEP, USB/DFU and several required platform devices remain incomplete.");
            ui.label("Because of that, physical-device jailbreaks such as palera1n or Dopamine cannot be installed into this virtual machine as though it were a real iPhone. TrollStore and Apple-ID signing workflows are not integrated into this guest either.");
            ui.add_space(8.0);
            ui.add_enabled(false, egui::Button::new("Install signing tool  ·  unavailable for this guest"));
            ui.add_enabled(false, egui::Button::new("Install jailbreak  ·  unavailable for this guest"));
            ui.label(muted("These controls will only become available after Asterion has a compatible virtual signing or jailbreak implementation."));
            ui.label("Asterion keeps the per-instance Tools folder ready for future tools, but does not download or run incompatible installers.");
        });

        ui.add_space(12.0);
        card(ui, |ui| {
            ui.heading("Apple hardware emulation · iPhone X / A11");
            status_pill(
                ui,
                if apple_hardware::T8015_MACHINE_IMPLEMENTED {
                    "T8015 MACHINE IMPLEMENTED"
                } else {
                    "HARDWARE MODEL IN DEVELOPMENT"
                },
                !apple_hardware::T8015_MACHINE_IMPLEMENTED,
            );
            ui.add_space(5.0);
            ui.label(format!(
                "{} · {} · board {}",
                apple_hardware::IPHONE_X.name,
                apple_hardware::IPHONE_X.soc,
                apple_hardware::IPHONE_X.board_id,
            ));
            ui.label("CPU topology from the public T8015 device tree: 4 efficiency cores (Mistral) and 2 performance cores (Monsoon).");
            ui.label(format!(
                "{} of {} required hardware blocks fully verified in Asterion.",
                apple_hardware::implemented_component_count(),
                apple_hardware::REQUIRED_COMPONENTS.len(),
            ));
            ui.collapsing(
                format!(
                    "Known T8015 MMIO map · {} regions (not emulated yet)",
                    apple_hardware::SOC_MMIO_REGIONS.len(),
                ),
                |ui| {
                    for region in apple_hardware::SOC_MMIO_REGIONS {
                        ui.label(format!(
                            "{}  ·  base 0x{:X}  ·  size 0x{:X}",
                            region.name, region.base, region.size,
                        ));
                    }
                },
            );
            for component in apple_hardware::REQUIRED_COMPONENTS {
                ui.horizontal(|ui| {
                    let status = if apple_hardware::is_partial_component(component) {
                        "PARTIAL MODEL"
                    } else {
                        "NOT IMPLEMENTED"
                    };
                    ui.label(muted(status));
                    ui.label(component);
                });
            }
            ui.label(muted("The D22 QEMU machine is still under development and is not bootable yet."));
        });

        ui.add_space(12.0);
        card(ui, |ui| {
            ui.heading("Physical-device compatibility reference");
            ui.label("For a real iPhone X on iOS 16.5, palera1n supports A11 devices on iOS 15 and later, and TrollStore's CoreTrust compatibility includes iOS 16.5. These are physical-device tools, not D22 guest installers.");
            ui.add_space(6.0);
            if ui.button("Open TrollStore project").clicked() {
                open_url("https://github.com/opa334/TrollStore");
            }
            ui.label(muted("Always check the exact device and firmware guidance on the official project pages."));
        });

        ui.add_space(12.0);
        card(ui, |ui| {
            ui.heading("Official tools for real devices");
            ui.label("These are external references for separately connected physical Apple devices. They do not modify an Asterion virtual instance.");
            ui.add_space(7.0);
            if ui.button("Open palera1n documentation").clicked() {
                open_url("https://docs.palera.in/installing-palera1n/");
            }
            if ui.button("Open Dopamine project").clicked() {
                open_url("https://github.com/opa334/Dopamine");
            }
            ui.label(muted("Check the exact device identifier and iOS build on the official project before using any physical-device tool."));
        });
    }

    fn render_updates(&mut self, ui: &mut egui::Ui) {
        section_title(ui, "Asterion / Updates", "Application updates");
        ui.label(muted(format!("Installed version: {}", env!("CARGO_PKG_VERSION"))));
        ui.add_space(12.0);
        card(ui, |ui| {
            ui.heading("Keep Asterion up to date");
            ui.label("Asterion checks the project's GitHub Releases for a newer Windows installer. Updating replaces application files while leaving your saved instances and firmware in %LOCALAPPDATA%\\Asterion.");
            ui.add_space(7.0);
            ui.horizontal(|ui| {
                if ui.add_enabled(!self.update_checking, egui::Button::new("↻  Check for updates")).clicked() {
                    self.check_for_updates();
                }
                if self.update_checking {
                    ui.spinner();
                }
            });
            ui.label(&self.update_message);

            if let Some(update) = self.update_available.clone() {
                ui.separator();
                ui.label(egui::RichText::new(format!("Version {} is ready", update.version)).strong());
                if !update.changelog.trim().is_empty() {
                    ui.label(muted(update.changelog));
                }
                if ui.button("↓  Download and install update").clicked() {
                    let url = update.download_url;
                    let sender = self.sender.clone();
                    self.status = "Downloading the Asterion release installer…".into();
                    thread::spawn(move || {
                        if let Err(error) = updater::download_and_start_installer(&url) {
                            let _ = sender.send(WorkerMessage::UpdateInstallFailed(format!("{error:#}")));
                        }
                    });
                }
            } else {
                ui.label(muted("The updater becomes actionable once a Windows installer is attached to a published GitHub Release."));
            }
        });
    }
}

impl eframe::App for AsterionApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.process_worker_messages(ctx);
        apply_theme(ctx);

        egui::TopBottomPanel::top("topbar")
            .exact_height(64.0)
            .frame(egui::Frame::default().fill(color(19, 20, 24)))
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.add_space(14.0);
                    asterion_mark(ui, 39.0);
                    ui.add_space(9.0);
                    ui.vertical(|ui| {
                        ui.label(egui::RichText::new("ASTERION").size(15.0).strong().extra_letter_spacing(2.0));
                        ui.label(egui::RichText::new("iOS RESEARCH WORKSPACE").size(9.0).color(color(132, 136, 148)));
                    });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.add_space(16.0);
                        ui.label(egui::RichText::new(format!("v{}  ·  EXPERIMENTAL", env!("CARGO_PKG_VERSION")))
                            .size(10.0).strong().color(color(154, 159, 171)));
                    });
                });
            });

        egui::SidePanel::left("sidebar")
            .exact_width(214.0)
            .resizable(false)
            .frame(egui::Frame::default().fill(color(21, 22, 26)).inner_margin(egui::Margin::same(14)))
            .show(ctx, |ui| {
                ui.add_space(12.0);
                ui.label(eyebrow("WORKSPACE"));
                nav_item(ui, &mut self.page, Page::Overview, "▦", "Overview");
                nav_item(ui, &mut self.page, Page::Instances, "▣", "Instances");
                ui.add_space(18.0);
                ui.label(eyebrow("CONFIGURATION"));
                nav_item(ui, &mut self.page, Page::NewInstance, "＋", "New instance");
                ui.add_space(18.0);
                ui.label(eyebrow("ENVIRONMENT"));
                nav_item(ui, &mut self.page, Page::Tools, "⌘", "Signing & jailbreak");
                nav_item(ui, &mut self.page, Page::Updates, "↻", "Updates");

                ui.with_layout(egui::Layout::bottom_up(egui::Align::Min), |ui| {
                    ui.separator();
                    ui.label(egui::RichText::new("ASTERION  ·  OPEN SOURCE").size(9.0).color(color(118, 122, 134)));
                    ui.label(egui::RichText::new("Experimental virtualization").size(9.0).color(color(91, 95, 107)));
                });
            });

        egui::TopBottomPanel::bottom("statusbar")
            .exact_height(30.0)
            .frame(egui::Frame::default().fill(color(20, 21, 25)))
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.add_space(12.0);
                    ui.label(egui::RichText::new("●").size(8.0).color(color(135, 175, 151)));
                    ui.label(egui::RichText::new(&self.status).size(10.0).color(color(166, 170, 181)));
                    if let Some(error) = &self.error {
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            ui.label(egui::RichText::new(error).size(10.0).color(egui::Color32::LIGHT_RED));
                        });
                    }
                });
            });

        egui::CentralPanel::default()
            .frame(egui::Frame::default().fill(color(27, 28, 33)).inner_margin(egui::Margin::same(25)))
            .show(ctx, |ui| {
                egui::ScrollArea::vertical().show(ui, |ui| {
                    match self.page {
                        Page::Overview => self.render_overview(ui),
                        Page::Instances => self.render_instances(ui),
                        Page::NewInstance => self.render_new_instance(ui),
                        Page::Tools => self.render_tools(ui),
                        Page::Updates => self.render_updates(ui),
                    }
                });
            });
    }
}

fn version_parts(version: &str) -> Vec<u32> {
    version.split('.').map(|part| part.parse().unwrap_or(0)).collect()
}

fn color(r: u8, g: u8, b: u8) -> egui::Color32 {
    egui::Color32::from_rgb(r, g, b)
}

fn muted(text: impl Into<String>) -> egui::RichText {
    egui::RichText::new(text.into()).size(11.0).color(color(147, 152, 164))
}

fn eyebrow(text: &str) -> egui::RichText {
    egui::RichText::new(text.to_uppercase()).size(9.0).strong().color(color(129, 134, 147))
}

fn section_title(ui: &mut egui::Ui, eyebrow_text: &str, title: &str) {
    ui.label(eyebrow(eyebrow_text));
    ui.add_space(3.0);
    ui.heading(egui::RichText::new(title).size(23.0).strong());
}

fn card(ui: &mut egui::Ui, content: impl FnOnce(&mut egui::Ui)) {
    egui::Frame::group(ui.style())
        .fill(color(32, 33, 39))
        .stroke(egui::Stroke::new(1.0_f32, color(48, 50, 58)))
        .inner_margin(egui::Margin::same(14))
        .show(ui, content);
}

fn metric_card(ui: &mut egui::Ui, title: &str, value: &str, detail: &str) {
    card(ui, |ui| {
        ui.label(eyebrow(title));
        ui.add_space(3.0);
        ui.heading(egui::RichText::new(value).size(24.0).strong());
        ui.label(muted(detail));
    });
}

fn status_pill(ui: &mut egui::Ui, label: &str, warning: bool) {
    let fill = if warning { color(65, 52, 43) } else { color(43, 61, 52) };
    let foreground = if warning { color(221, 183, 145) } else { color(164, 207, 178) };
    egui::Frame::default()
        .fill(fill)
        .inner_margin(egui::Margin { left: 7, right: 7, top: 3, bottom: 3 })
        .show(ui, |ui| {
            ui.label(egui::RichText::new(label).size(9.0).strong().color(foreground));
        });
}

fn asterion_mark(ui: &mut egui::Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(egui::vec2(size, size), egui::Sense::hover());
    let painter = ui.painter_at(rect);
    let center = rect.center();
    let radius = size * 0.44;
    painter.circle_filled(center, size * 0.49, color(35, 37, 44));
    painter.circle_stroke(center, radius, egui::Stroke::new(1.2_f32, color(91, 96, 110)));

    let top = egui::pos2(center.x, center.y - size * 0.30);
    let left = egui::pos2(center.x - size * 0.24, center.y + size * 0.26);
    let right = egui::pos2(center.x + size * 0.24, center.y + size * 0.26);
    let cross_left = egui::pos2(center.x - size * 0.14, center.y + size * 0.03);
    let cross_right = egui::pos2(center.x + size * 0.14, center.y + size * 0.03);
    let stroke = egui::Stroke::new((size * 0.075).max(1.8), color(225, 228, 235));
    painter.line_segment([left, top], stroke);
    painter.line_segment([top, right], stroke);
    painter.line_segment([cross_left, cross_right], stroke);
    painter.circle_filled(egui::pos2(center.x + size * 0.31, center.y - size * 0.29), size * 0.055, color(225, 228, 235));
}

fn nav_item(ui: &mut egui::Ui, page: &mut Page, target: Page, symbol: &str, label: &str) {
    let selected = *page == target;
    let text = format!("{symbol}   {label}");
    let width = ui.available_width();
    let response = ui.add_sized(
        [width, 35.0],
        egui::Button::new(egui::RichText::new(text).size(12.0).strong())
            .fill(if selected { color(54, 56, 65) } else { egui::Color32::TRANSPARENT }),
    );
    if response.clicked() {
        *page = target;
    }
}

fn instance_summary(ui: &mut egui::Ui, instance: &Instance) {
    card(ui, |ui| {
        ui.horizontal(|ui| {
            asterion_mark(ui, 26.0);
            ui.vertical(|ui| {
                ui.label(egui::RichText::new(&instance.name).strong());
                ui.label(muted(format!("{} · iOS {} · {}", instance.product_type, instance.ios_version, instance.build)));
            });
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                status_pill(ui, "STORED", true);
            });
        });
    });
}

fn open_path(path: &std::path::Path) {
    #[cfg(windows)]
    {
        let _ = Command::new("explorer.exe").arg(path).spawn();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("xdg-open").arg(path).spawn();
    }
}

fn open_url(url: &str) {
    #[cfg(windows)]
    {
        let _ = Command::new("cmd").args(["/C", "start", "", url]).spawn();
    }
    #[cfg(target_os = "linux")]
    {
        let _ = Command::new("xdg-open").arg(url).spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = Command::new("open").arg(url).spawn();
    }
}

fn apply_theme(ctx: &egui::Context) {
    let mut visuals = egui::Visuals::dark();
    visuals.panel_fill = color(27, 28, 33);
    visuals.window_fill = color(32, 33, 39);
    visuals.extreme_bg_color = color(17, 18, 22);
    visuals.faint_bg_color = color(40, 42, 49);
    visuals.override_text_color = Some(color(232, 234, 239));
    visuals.widgets.noninteractive.bg_fill = color(31, 32, 38);
    visuals.widgets.inactive.bg_fill = color(45, 47, 55);
    visuals.widgets.hovered.bg_fill = color(59, 62, 72);
    visuals.widgets.active.bg_fill = color(76, 79, 91);
    visuals.widgets.noninteractive.fg_stroke.color = color(190, 194, 204);
    visuals.widgets.inactive.fg_stroke.color = color(220, 222, 230);
    visuals.widgets.hovered.fg_stroke.color = egui::Color32::WHITE;
    visuals.selection.bg_fill = color(79, 83, 96);
    visuals.selection.stroke.color = egui::Color32::WHITE;
    visuals.window_stroke.color = color(54, 57, 66);
    ctx.set_visuals(visuals);
}

fn main() -> eframe::Result<()> {
    // The matching SVG brand mark is shipped in assets/; this painter draws
    // the same vector mark directly so it stays crisp at every UI scale.
    let _brand_asset = include_str!("../assets/asterion-mark.svg");
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1120.0, 790.0])
            .with_min_inner_size([820.0, 640.0]),
        ..Default::default()
    };

    eframe::run_native(
        "Asterion",
        options,
        Box::new(|_cc| Ok(Box::<AsterionApp>::default())),
    )
}

#[cfg(test)]
mod tests {
    use super::version_parts;

    #[test]
    fn compares_numeric_firmware_versions() {
        assert!(version_parts("16.10") > version_parts("16.9"));
        assert_eq!(version_parts("16.5"), vec![16, 5]);
    }
}
