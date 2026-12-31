[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ArchivePath,
    [string]$ApiBase = "",
    [string]$WebBase = ""
)

$ErrorActionPreference = "Stop"
$ArchivePath = [IO.Path]::GetFullPath($ArchivePath)
if (-not (Test-Path -LiteralPath $ArchivePath -PathType Leaf)) {
    throw "Release archive not found: $ArchivePath"
}
$TempParent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd("\")
$TestRoot = [IO.Path]::GetFullPath((Join-Path $TempParent ("wechat-visual-director-package-test-" + [Guid]::NewGuid().ToString("N"))))
if (-not $TestRoot.StartsWith($TempParent + "\", [StringComparison]::OrdinalIgnoreCase)) {
    throw "The package-test cleanup path escaped its temporary parent."
}
$ExtractRoot = Join-Path $TestRoot "extracted"
$InstallRoot = Join-Path $TestRoot "installed"
$HostHome = Join-Path $TestRoot "host"
if (-not $WebBase -and $ApiBase) { $WebBase = $ApiBase -replace '/api/v1$', '' }
if (-not $WebBase) {
    # Some Windows hosts put dynamically allocated ports below 10000.
    for ($Attempt = 0; $Attempt -lt 32; $Attempt++) {
        $Port = Get-Random -Minimum 49152 -Maximum 65536
        $Listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
        try {
            $Listener.Start()
            $WebBase = "http://127.0.0.1:$Port"
            break
        } catch [Net.Sockets.SocketException] {
            continue
        } finally {
            $Listener.Stop()
        }
    }
    if (-not $WebBase) { throw "No free high loopback port for the isolated package test." }
}
if (-not $ApiBase) { $ApiBase = "$WebBase/api/v1" }
if ($WebBase -notmatch '^http://127\.0\.0\.1:([1-9][0-9]{4})$' -or
    [int]$Matches[1] -gt 65535 -or $ApiBase -ne "$WebBase/api/v1") {
    throw "Use a dedicated high loopback port for this isolated package test."
}
New-Item -ItemType Directory -Force -Path $ExtractRoot, $HostHome | Out-Null

$PreviousApi = $env:VISUAL_DIRECTOR_API_BASE
$PreviousWeb = $env:VISUAL_DIRECTOR_WEB_BASE
$PreviousHostHome = $env:VISUAL_DIRECTOR_HOST_HOME
try {
    $env:VISUAL_DIRECTOR_API_BASE = $null
    $env:VISUAL_DIRECTOR_WEB_BASE = $null
    $env:VISUAL_DIRECTOR_HOST_HOME = $HostHome
    Expand-Archive -LiteralPath $ArchivePath -DestinationPath $ExtractRoot -Force
    $PackageRoot = Join-Path $ExtractRoot "wechat-visual-director"
    $Manifest = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PackageRoot "release-manifest.json") | ConvertFrom-Json
    if ([bool]$Manifest.requires_system_python) { throw "Manifest does not declare zero system Python dependency." }
    $BundledPython = Join-Path $PackageRoot "runtime\python\python.exe"
    & $BundledPython -c "import fastapi, PIL, uvicorn, visual_director, yaml"
    if ($LASTEXITCODE -ne 0) { throw "Bundled runtime import probe failed." }

    $Bootstrap = Join-Path $PackageRoot "scripts\bootstrap.ps1"
    $Raw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Bootstrap -Isolated -InstallRoot $InstallRoot -HostHome $HostHome -ApiBase $ApiBase -WebBase $WebBase
    $BootstrapResult = (@($Raw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $BootstrapResult.ok) { throw "Bootstrap failed: $($BootstrapResult | ConvertTo-Json -Compress -Depth 8)" }
    if (-not $BootstrapResult.installation.runtime_match) { throw "Installed runtime identity mismatch." }
    if ($BootstrapResult.api_base -ne $ApiBase -or $BootstrapResult.web_base -ne $WebBase) {
        throw "Bootstrap ignored the requested test endpoint."
    }
    if (-not $BootstrapResult.data_continuity.checked -or -not $BootstrapResult.data_continuity.preserved) {
        throw "Package installation did not verify data continuity."
    }
    if ($BootstrapResult.runtime_mode -ne "bundled_python" -or -not $BootstrapResult.bundled_runtime) {
        throw "Installer did not select bundled Python."
    }
    if (-not $BootstrapResult.first_install) { throw "Fresh package install was not marked as first_install." }
    if ($BootstrapResult.first_run_guide.schema_version -ne "first_run_guide.v0.1") {
        throw "Fresh package install did not return the first-run guide."
    }
    if (@($BootstrapResult.first_run_guide.lines).Count -ne 4) {
        throw "First-run guide must remain concise."
    }
    if ($BootstrapResult.onboarding_pending -ne $true) { throw "Fresh guide must remain pending until user acknowledgement." }
    foreach ($SkillRoot in @(
        (Join-Path $HostHome ".codex\skills\wechat-visual-director"),
        (Join-Path $HostHome ".agents\skills\wechat-visual-director"),
        (Join-Path $HostHome ".config\opencode\skills\wechat-visual-director")
    )) {
        if (-not (Test-Path -LiteralPath (Join-Path $SkillRoot "SKILL.md") -PathType Leaf)) {
            throw "Lightweight Skill registration is missing: $SkillRoot"
        }
        foreach ($Forbidden in @("apps", "docs", ".github")) {
            if (Test-Path -LiteralPath (Join-Path $SkillRoot $Forbidden)) {
                throw "Source directory leaked into lightweight Skill registration: $Forbidden"
            }
        }
    }

    Copy-Item -LiteralPath (Join-Path $InstallRoot "runtime\runtime.json") -Destination (Join-Path $TestRoot "started.json")
    $Launcher = [string]$BootstrapResult.launcher
    $DoctorRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher doctor --json
    $Doctor = (@($DoctorRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Doctor.ok -or -not $Doctor.core_ready -or -not $Doctor.workbench_ready) { throw "Doctor failed." }
    if (-not $Doctor.installation.runtime_match -or $Doctor.api_base -ne $ApiBase -or $Doctor.web_base -ne $WebBase) {
        throw "Bare doctor did not find the original installation."
    }
    if ($Doctor.setup.onboarding_pending -ne $true -or @($Doctor.setup.first_run_guide.lines).Count -ne 4) {
        throw "A repeated health check lost the pending first-run guide."
    }

    # Source-only paths can pass unit tests but fail from bundled site-packages.
    $Gallery = Invoke-RestMethod -Uri ($ApiBase.TrimEnd("/") + "/theme-gallery")
    if ($Gallery.schema_version -ne "theme_gallery.v0.5" -or @($Gallery.themes).Count -ne 26) {
        throw "The packaged theme gallery is incomplete."
    }
    foreach ($Theme in $Gallery.themes) {
        if (@($Theme.foundation_specimens).Count -ne 14 -or @($Theme.components).Count -ne 12 -or
            [string]::IsNullOrWhiteSpace([string]$Theme.article_preview_html)) {
            throw "The packaged gallery lost production specimens: $($Theme.id)"
        }
    }

    $Sample = Join-Path $PackageRoot "samples\skill-alpha\canonical-article.md"
    $TaskRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher task create --file $Sample --json
    $Task = (@($TaskRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Task.ok -or [string]::IsNullOrWhiteSpace([string]$Task.task_id)) { throw "Sample task creation failed." }
    if ($Task.opened -ne $false -or $null -ne $Task.review_url) { throw "Raw sample was offered as a reviewable draft." }
    $ReadyRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher task list --json
    $Ready = (@($ReadyRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Ready.ok -or $Ready.total -ne 0) { throw "Unplanned sample leaked into recent tasks." }
    $ListRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher task list --include-unplanned --json
    $TaskList = (@($ListRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $TaskList.ok -or $TaskList.total -ne 1 -or $TaskList.items[0].id -ne $Task.task_id -or
        $null -ne $TaskList.items[0].review_url) {
        throw "Packaged CLI could not find the existing sample task."
    }

    & $BundledPython -B (Join-Path $PSScriptRoot "check-package-endpoint.py") $InstallRoot $HostHome $WebBase $Task.task_id
    if ($LASTEXITCODE -ne 0) { throw "Packaged endpoint recovery failed." }

    # Reinstall the occupied dataset without telling the installer its previous port.
    $Raw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Bootstrap -Isolated -InstallRoot $InstallRoot -HostHome $HostHome
    $Upgrade = (@($Raw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Upgrade.ok -or -not $Upgrade.installation.runtime_match -or
        $Upgrade.api_base -ne $ApiBase -or $Upgrade.web_base -ne $WebBase -or -not $Upgrade.data_continuity.preserved -or
        $Upgrade.data_continuity.before_task_count -ne 1 -or $Upgrade.installation.running_task_count -ne 1) {
        throw "Reinstall did not preserve the sample task."
    }
    $RestoredRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher task status $Task.task_id --json
    $Restored = (@($RestoredRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Restored.ok -or $Restored.task_id -ne $Task.task_id -or $null -ne $Restored.review_url) {
        throw "The original unplanned task is no longer recoverable after reinstall."
    }

    & powershell -NoProfile -ExecutionPolicy Bypass -File $Launcher stop --json | Out-Null
    $DatabasePath = Join-Path $InstallRoot "data\visual-director.db"
    $DatabaseHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $DatabasePath).Hash
    $UninstallRaw = & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $InstallRoot "uninstall.ps1") -InstallRoot $InstallRoot -HostHome $HostHome
    $Uninstall = (@($UninstallRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if (-not $Uninstall.ok -or $Uninstall.mode -ne "preserve_data" -or
        -not (Test-Path -LiteralPath $DatabasePath -PathType Leaf) -or
        (Get-FileHash -Algorithm SHA256 -LiteralPath $DatabasePath).Hash -ne $DatabaseHash) {
        throw "Default uninstall did not preserve the existing database."
    }
    if (Test-Path -LiteralPath (Join-Path $HostHome ".codex\skills\wechat-visual-director")) {
        throw "Codex Skill registration survived uninstall."
    }

    [ordered]@{
        ok = $true
        schema_version = "windows_release_smoke_test.v0.1"
        version = $Manifest.application_version
        runtime = $Manifest.python_runtime
        task_id = $Task.task_id
        default_uninstall_preserved_database = $true
        archive = $ArchivePath
    } | ConvertTo-Json -Depth 5 -Compress
} finally {
    try {
        $StableLauncher = Join-Path $InstallRoot "visual-director.ps1"
        if (Test-Path -LiteralPath $StableLauncher) {
            & powershell -NoProfile -ExecutionPolicy Bypass -File $StableLauncher stop --json 2>$null | Out-Null
        }
    } finally {
        $env:VISUAL_DIRECTOR_API_BASE = $PreviousApi
        $env:VISUAL_DIRECTOR_WEB_BASE = $PreviousWeb
        $env:VISUAL_DIRECTOR_HOST_HOME = $PreviousHostHome
    }
    if (Test-Path -LiteralPath $TestRoot) {
        Remove-Item -LiteralPath $TestRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
