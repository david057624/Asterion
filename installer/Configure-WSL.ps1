# Configure WSL 2 resources for Asterion without discarding unrelated user settings.
$ErrorActionPreference = "Stop"

try {
    $computer = Get-CimInstance Win32_ComputerSystem
    $ramGiB = [math]::Floor($computer.TotalPhysicalMemory / 1GB)
    $logicalProcessors = [int]$computer.NumberOfLogicalProcessors

    # Reserve resources for Windows while giving QEMU enough room.
    $memoryGiB = [int][math]::Floor($ramGiB * 0.65)
    $memoryGiB = [math]::Max(4, [math]::Min(10, $memoryGiB))
    $processors = [math]::Max(2, [math]::Min(12, [int][math]::Floor($logicalProcessors * 0.6)))
    $swapGiB = 4

    $configPath = Join-Path $env:USERPROFILE ".wslconfig"
    $lines = [System.Collections.Generic.List[string]]::new()
    if (Test-Path $configPath) {
        Get-Content -LiteralPath $configPath | ForEach-Object { $lines.Add($_) }
    }

    $sectionStart = -1
    $sectionEnd = $lines.Count
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim() -match '^\[wsl2\]$') {
            $sectionStart = $i
            for ($j = $i + 1; $j -lt $lines.Count; $j++) {
                if ($lines[$j].Trim() -match '^\[.+\]$') {
                    $sectionEnd = $j
                    break
                }
            }
            break
        }
    }

    if ($sectionStart -lt 0) {
        if ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -ne "") {
            $lines.Add("")
        }
        $lines.Add("[wsl2]")
        $sectionStart = $lines.Count - 1
        $sectionEnd = $lines.Count
    }

    $settings = [ordered]@{
        memory = "${memoryGiB}GB"
        processors = "$processors"
        swap = "${swapGiB}GB"
    }

    foreach ($key in $settings.Keys) {
        $found = $false
        for ($i = $sectionStart + 1; $i -lt $sectionEnd; $i++) {
            if ($lines[$i] -match "^\s*$key\s*=") {
                $lines[$i] = "$key=$($settings[$key])"
                $found = $true
            }
        }
        if (-not $found) {
            $lines.Insert($sectionEnd, "$key=$($settings[$key])")
            $sectionEnd++
        }
    }

    Set-Content -LiteralPath $configPath -Value $lines -Encoding utf8
    Write-Host "Configured WSL2: memory=$($settings.memory), processors=$processors, swap=$($settings.swap)."

    $wsl = Join-Path $env:WINDIR "System32\wsl.exe"
    if (Test-Path $wsl) {
        & $wsl --set-default-version 2
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Could not set the WSL default version. Complete WSL installation and rerun 'wsl --set-default-version 2'."
        }
        & $wsl --shutdown
    }
    Write-Host "Asterion's Linux/QEMU packages are installed automatically on the first iOS boot."
}
catch {
    Write-Warning "WSL configuration could not be completed automatically: $($_.Exception.Message)"
    Write-Warning "You can rerun Configure-WSL.ps1 from the Asterion installer folder or configure WSL manually."
}
