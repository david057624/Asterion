use anyhow::{Context, Result};
use serde_json::Value;
use std::{fs::File, io, process::Command};

const RELEASE_API: &str = "https://api.github.com/repos/david057624/Asterion/releases/latest";

#[derive(Debug, Clone)]
pub struct UpdateInfo {
    pub version: String,
    pub download_url: String,
    pub changelog: String,
}

fn version_parts(value: &str) -> Vec<u64> {
    value.trim_start_matches(|c| c == 'v' || c == 'V')
        .split('.')
        .map(|part| part.split_once('-').map(|(n, _)| n).unwrap_or(part).parse().unwrap_or(0))
        .collect()
}

pub fn check_for_update(current_version: &str) -> Result<Option<UpdateInfo>> {
    let response = reqwest::blocking::Client::builder()
        .user_agent(concat!("Asterion/", env!("CARGO_PKG_VERSION")))
        .build()?
        .get(RELEASE_API)
        .send()
        .context("Could not contact the Asterion update service")?;

    if response.status() == reqwest::StatusCode::NOT_FOUND {
        return Ok(None);
    }
    let payload: Value = response.error_for_status()?.json()?;
    let tag = payload["tag_name"].as_str().unwrap_or_default();
    if tag.is_empty() || version_parts(tag) <= version_parts(current_version) {
        return Ok(None);
    }

    let assets = payload["assets"].as_array().cloned().unwrap_or_default();
    let asset = assets.iter().find(|item| item["name"].as_str() == Some("Asterion-Setup-x64.exe"));
    let Some(asset) = asset else {
        return Ok(None);
    };
    let Some(download_url) = asset["browser_download_url"].as_str() else {
        return Ok(None);
    };

    Ok(Some(UpdateInfo {
        version: tag.trim_start_matches(|c| c == 'v' || c == 'V').to_owned(),
        download_url: download_url.to_owned(),
        changelog: payload["body"].as_str().unwrap_or("Asterion update").to_owned(),
    }))
}

pub fn download_and_start_installer(url: &str) -> Result<()> {
    #[cfg(windows)]
    {
        let response = reqwest::blocking::Client::builder()
            .user_agent(concat!("Asterion/", env!("CARGO_PKG_VERSION")))
            .build()?
            .get(url)
            .send()
            .context("Could not download the Asterion installer")?
            .error_for_status()?;

        let path = std::env::temp_dir().join("Asterion-Update-Setup-x64.exe");
        let mut file = File::create(&path)?;
        let mut response = response;
        io::copy(&mut response, &mut file)?;
        file.sync_all()?;

        Command::new(&path)
            .args(["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
            .spawn()
            .with_context(|| format!("Could not start updater {}", path.display()))?;
        // The Inno Setup installer updates the application files. User data
        // stays in %LOCALAPPDATA%\\Asterion, outside the install directory.
        std::process::exit(0);
    }
    #[cfg(not(windows))]
    {
        let _ = url;
        anyhow::bail!("The self-updater currently supports the Windows installer only.");
    }
}
