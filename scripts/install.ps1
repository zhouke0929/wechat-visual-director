[CmdletBinding()]
param(
    [string]$InstallRoot = "",
    [string]$HostHome = "",
    [string]$UserDataHome = "",
    [switch]$Isolated,
    [string]$ApiBase = "",
    [string]$WebBase = "",
    [switch]$SkipDependencies,
    [switch]$MigrateLegacyData
)

$ErrorActionPreference = "Stop"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $Utf8NoBom
$OutputEncoding = $Utf8NoBom
$SourceRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Write-Failure([string]$Code, [string]$Message, [object]$Details = @{}) {
    @{
        ok = $false
        schema_version = "skill_install_result.v0.2"
        error = @{
            code = $Code
            message = $Message
            retryable = $true
            details = $Details
        }
    } | ConvertTo-Json -Depth 7 -Compress
    exit 2
}

function Write-InstallJson([string]$Path, [object]$Data) {
    $Temporary = "$Path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        $Data | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath $Temporary
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            [IO.File]::Replace($Temporary, $Path, [NullString]::Value)
        } else {
            [IO.File]::Move($Temporary, $Path)
        }
    } finally {
        Remove-Item -LiteralPath $Temporary -Force -ErrorAction SilentlyContinue
    }
}

function Resolve-AbsolutePath([string]$PathValue) {
    if ([IO.Path]::IsPathRooted($PathValue)) {
        return [IO.Path]::GetFullPath($PathValue)
    }
    return [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $PathValue))
}

function Assert-ChildPath([string]$Parent, [string]$Child) {
    $ParentFull = [IO.Path]::GetFullPath($Parent).TrimEnd("\") + "\"
    $ChildFull = [IO.Path]::GetFullPath($Child)
    if (-not $ChildFull.StartsWith($ParentFull, [StringComparison]::OrdinalIgnoreCase)) {
        Write-Failure "unsafe_install_path" "The computed install path escaped the selected install root." @{
            install_root = $Parent
            computed_path = $Child
        }
    }
}

function Move-WvdInstallDirectory([string]$From, [string]$To) {
    # Windows can briefly keep a copied or probed executable open.
    for ($Attempt = 0; $Attempt -lt 6; $Attempt++) {
        try { [IO.Directory]::Move($From, $To); return }
        catch [IO.IOException], [UnauthorizedAccessException] {
            if ($Attempt -eq 5 -or (Test-Path -LiteralPath $To)) { throw }
            Start-Sleep -Milliseconds (150 * ($Attempt + 1))
        }
    }
}

function Remove-OldVersionDirectories(
    [string]$VersionsDirectory,
    [string[]]$KeepVersions,
    [string]$ProtectedSourceRoot
) {
    $Removed = @()
    $Failed = @()
    $VersionsFull = [IO.Path]::GetFullPath($VersionsDirectory).TrimEnd("\")
    $SourceFull = [IO.Path]::GetFullPath($ProtectedSourceRoot).TrimEnd("\")
    $Keep = @($KeepVersions | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique)

    if (-not (Test-Path -LiteralPath $VersionsFull -PathType Container)) {
        return [ordered]@{ removed = $Removed; failed = $Failed }
    }

    foreach ($Directory in Get-ChildItem -LiteralPath $VersionsFull -Directory) {
        if ($Keep -contains $Directory.Name) {
            continue
        }
        $Candidate = [IO.Path]::GetFullPath($Directory.FullName).TrimEnd("\")
        $Parent = [IO.Path]::GetFullPath($Directory.Parent.FullName).TrimEnd("\")
        if (
            -not $Parent.Equals($VersionsFull, [StringComparison]::OrdinalIgnoreCase) -or
            $Candidate.Equals($SourceFull, [StringComparison]::OrdinalIgnoreCase)
        ) {
            $Failed += [ordered]@{ path = $Candidate; reason = "unsafe_cleanup_path" }
            continue
        }
        try {
            Remove-Item -LiteralPath $Candidate -Recurse -Force
            $Removed += $Candidate
        } catch {
            $Failed += [ordered]@{ path = $Candidate; reason = $_.Exception.Message }
        }
    }
    return [ordered]@{ removed = $Removed; failed = $Failed }
}

function Copy-ApplicationSource(
    [string]$CurrentSource,
    [string]$CurrentDestination,
    [string]$RelativePath = ""
) {
    $ExcludedDirectoryPaths = @(
        ".git",
        ".tmp",
        ".pnpm-store",
        "artifacts",
        "apps/api/.venv",
        "apps/api/data",
        "apps/web/node_modules",
        "apps/web/.next"
    )
    if (-not [string]::IsNullOrWhiteSpace($script:InstallSourceExclusion)) {
        $ExcludedDirectoryPaths += $script:InstallSourceExclusion
    }
    $ExcludedDirectoryNames = @(
        ".runtime",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache"
    )
    $ExcludedFileNames = @(
        ".env",
        ".env.local",
        ".env.production.local"
    )

    New-Item -ItemType Directory -Force -Path $CurrentDestination | Out-Null
    foreach ($Item in Get-ChildItem -Force -LiteralPath $CurrentSource) {
        $ChildRelativePath = if ([string]::IsNullOrWhiteSpace($RelativePath)) {
            $Item.Name
        } else {
            "$RelativePath/$($Item.Name)"
        }
        $NormalizedRelativePath = $ChildRelativePath.Replace("\", "/")

        if ($Item.PSIsContainer) {
            if (
                ($ExcludedDirectoryPaths -contains $NormalizedRelativePath) -or
                ($ExcludedDirectoryNames -contains $Item.Name) -or
                $Item.Name.StartsWith(".pytest-tmp", [StringComparison]::OrdinalIgnoreCase)
            ) {
                continue
            }
            Copy-ApplicationSource `
                -CurrentSource $Item.FullName `
                -CurrentDestination (Join-Path $CurrentDestination $Item.Name) `
                -RelativePath $NormalizedRelativePath
            continue
        }

        if (
            ($ExcludedFileNames -contains $Item.Name) -or
            $Item.Name.EndsWith(".pyc", [StringComparison]::OrdinalIgnoreCase) -or
            $Item.Name.EndsWith(".log", [StringComparison]::OrdinalIgnoreCase)
        ) {
            continue
        }
        Copy-Item -LiteralPath $Item.FullName -Destination (Join-Path $CurrentDestination $Item.Name) -Force
    }
}

function Register-HostSkill(
    [string]$ApplicationRoot,
    [string]$UserHomeOverride = ""
) {
    $UserHome = $UserHomeOverride
    if ([string]::IsNullOrWhiteSpace($UserHome)) {
        $UserHome = [Environment]::GetFolderPath("UserProfile")
    }
    if ([string]::IsNullOrWhiteSpace($UserHome)) { $UserHome = $HOME }
    if ([string]::IsNullOrWhiteSpace($UserHome)) {
        Write-Failure "user_home_missing" "A user home directory is required to register the Agent Skill."
    }
    $SkillFile = Join-Path $ApplicationRoot "skills\wechat-visual-director\SKILL.md"
    if (-not (Test-Path -LiteralPath $SkillFile -PathType Leaf)) {
        Write-Failure "skill_file_missing" "The lightweight Skill package was not found." @{ expected = $SkillFile }
    }
    try {
        $SyncPython = if ($HasBundledRuntime) { $BundledPython } elseif ($DependenciesInstalled) {
            $VenvPython
        } else { (Get-Command python -ErrorAction Stop).Source }
        $UserHome = [IO.Path]::GetFullPath($UserHome)
        $Raw = & $SyncPython (Join-Path $ApplicationRoot 'scripts\sync-workbuddy-skill.py') --register $UserHome $InstallRoot $Version
        $SyncExit = $LASTEXITCODE
        $Registration = (@($Raw) -join [Environment]::NewLine) | ConvertFrom-Json
        if ($SyncExit -ne 0 -or -not $Registration.generic_skill_root) {
            Write-Failure "host_skill_registration_failed" "Host registration failed. Check local permissions and retry." @{
                reason = $Registration.error.details.reason
            }
        }
        return $Registration
    } catch {
        Write-Failure "host_skill_registration_failed" "Could not safely register the host Agent Skill." @{
            reason = $_.Exception.Message
        }
    }
}

$VersionFile = Join-Path $SourceRoot "VERSION"
if (-not (Test-Path -LiteralPath $VersionFile -PathType Leaf)) {
    Write-Failure "version_file_missing" "VERSION was not found in the source package." @{ root = $SourceRoot }
}
$Version = (Get-Content -Raw -Encoding UTF8 -LiteralPath $VersionFile).Trim()
if ($Version -notmatch "^[0-9A-Za-z][0-9A-Za-z.-]{0,63}$") {
    Write-Failure "version_invalid" "VERSION contains an unsupported value." @{ version = $Version }
}

try {
    . (Join-Path $SourceRoot 'skills\wechat-visual-director\scripts\windows-install-paths.ps1')
    $UserDataHome = Get-WvdUserDataHome $UserDataHome $HostHome -Isolated:$Isolated
    $Location = Resolve-WvdInstallLocation $InstallRoot $UserDataHome
    $InstallRoot = $Location.actual_root
    Assert-WvdDataHomeSeparation $UserDataHome $InstallRoot
} catch {
    $Failure = Get-WvdPathFailure $_.Exception
    Write-Failure $Failure.code $Failure.message $Failure.details
}
$SourcePrefix = [IO.Path]::GetFullPath($SourceRoot).TrimEnd("\") + "\"
$InstallRootFull = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
if ($InstallRootFull.Equals([IO.Path]::GetFullPath($SourceRoot).TrimEnd("\"), [StringComparison]::OrdinalIgnoreCase)) {
    Write-Failure "install_root_is_source" "The persistent install root cannot be the source repository itself." @{
        source_root = $SourceRoot
        install_root = $InstallRoot
    }
}
# Resolve again after creation: a new directory may itself trigger app virtualization.
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
$InstallRoot = Get-WvdCanonicalInstallRoot $InstallRoot
$Location.actual_root = $InstallRoot
$Location.redirected = (-not $Location.requested_root.Equals($InstallRoot, [StringComparison]::OrdinalIgnoreCase))
$InstallRootFull = $InstallRoot.TrimEnd('\')
$script:InstallSourceExclusion = $null
if ($InstallRootFull.StartsWith($SourcePrefix, [StringComparison]::OrdinalIgnoreCase)) {
    $script:InstallSourceExclusion = $InstallRootFull.Substring($SourcePrefix.Length).Replace("\", "/")
}
$VersionsRoot = Join-Path $InstallRoot "versions"
$VersionRoot = Join-Path $VersionsRoot $Version
$DataRoot = Join-Path $InstallRoot "data"
$ConfigRoot = Join-Path $InstallRoot "config"
$RuntimeRoot = Join-Path $InstallRoot "runtime"
$ConfigFile = Join-Path $ConfigRoot ".env.local"
$StableLauncher = Join-Path $InstallRoot "visual-director.ps1"
$StableCmdLauncher = Join-Path $InstallRoot "visual-director.cmd"
$StableUninstaller = Join-Path $InstallRoot "uninstall.ps1"
$ManifestPath = Join-Path $InstallRoot "install.json"
$HistoryPath = Join-Path $ConfigRoot "install-history.json"

Assert-ChildPath $InstallRoot $VersionsRoot
Assert-ChildPath $InstallRoot $VersionRoot
Assert-ChildPath $InstallRoot $DataRoot
Assert-ChildPath $InstallRoot $ConfigRoot
Assert-ChildPath $InstallRoot $RuntimeRoot

# Reject corrupt metadata before the package or any host registration is replaced.
$PreviousVersion = $null
$VersionPattern = '^[0-9A-Za-z][0-9A-Za-z.-]{0,63}$'
if (Test-Path -LiteralPath $HistoryPath) {
    try {
        $InstallHistory = Get-Content -Raw -Encoding UTF8 -LiteralPath $HistoryPath | ConvertFrom-Json
        if ($InstallHistory.last_version -isnot [string] -or $InstallHistory.last_version -notmatch $VersionPattern) {
            throw "Invalid version in install history."
        }
        $PreviousVersion = $InstallHistory.last_version
    } catch {
        Write-Failure "install_history_invalid" "The preserved installation history is invalid." @{ history = $HistoryPath }
    }
}
if (Test-Path -LiteralPath $ManifestPath) {
    try {
        $PreviousManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $ManifestPath | ConvertFrom-Json
        if ($PreviousManifest.current_version -isnot [string] -or $PreviousManifest.current_version -notmatch $VersionPattern -or
            ($PreviousManifest.previous_version -and $PreviousManifest.previous_version -notmatch $VersionPattern)) {
            throw "Invalid version in installation manifest."
        }
        if ($PreviousManifest.current_version -eq $Version) {
            $PreviousVersion = [string]$PreviousManifest.previous_version
        } else {
            $PreviousVersion = $PreviousManifest.current_version
        }
    } catch {
        Write-Failure "existing_manifest_invalid" "The existing persistent install metadata is invalid." @{ manifest = $ManifestPath }
    }
}

if (-not (Test-Path -LiteralPath (Join-Path $SourceRoot 'apps\web\dist\index.html') -PathType Leaf)) {
    Write-Failure 'prebuilt_workbench_missing' 'The release package does not contain the prebuilt workbench.'
}
$HasBundledRuntime = Test-Path -LiteralPath (Join-Path $SourceRoot 'runtime\python\python.exe') -PathType Leaf
if (-not $UserDataHome) {
    $AddressArgs = @('address', '--install-root', $InstallRoot)
    if ($ApiBase) { $AddressArgs += @('--api-base', $ApiBase) }
    if ($WebBase) { $AddressArgs += @('--web-base', $WebBase) }
    try {
        $CheckPython = if ($HasBundledRuntime) { Join-Path $SourceRoot 'runtime\python\python.exe' } else { (Get-Command python -ErrorAction Stop).Source }
        $AddressRaw = & $CheckPython (Join-Path $SourceRoot 'scripts\check-upgrade-data.py') @AddressArgs
        $AddressExit = $LASTEXITCODE
        $Address = $AddressRaw | ConvertFrom-Json
    } catch {
        if ($HasBundledRuntime) { Write-Failure 'bundled_runtime_invalid' 'The packaged workbench address check could not start.' }
        Write-Failure 'upgrade_check_runtime_missing' 'The Python workbench address check could not start.'
    }
    if ($AddressExit -ne 0 -or -not $Address.api_base -or -not $Address.web_base) {
        if ($Address.error.code) { Write-Failure $Address.error.code $Address.error.message $Address.error.details }
        Write-Failure 'invalid_workbench_address' 'The packaged workbench address check failed.'
    }
}
$UseStage = $HasBundledRuntime -or $SkipDependencies
$CopyRoot = if ($UseStage) { Join-Path $VersionsRoot ('.staging-' + [guid]::NewGuid().ToString('N')) } else { $VersionRoot }
Assert-ChildPath $VersionsRoot $CopyRoot
if (-not $UseStage -and (Test-Path -LiteralPath $VersionRoot)) {
    try {
        Remove-Item -LiteralPath $VersionRoot -Recurse -Force
    } catch {
        Write-Failure "version_root_cleanup_failed" "Could not refresh the existing installed version directory." @{
            version_root = $VersionRoot
            reason = $_.Exception.Message
        }
    }
}
New-Item -ItemType Directory -Force -Path $CopyRoot, $DataRoot, $ConfigRoot, $RuntimeRoot | Out-Null

try {
try {
    Copy-ApplicationSource -CurrentSource $SourceRoot -CurrentDestination $CopyRoot
} catch {
    Write-Failure "source_copy_failed" "Could not copy the application into the persistent version directory." @{
        source_root = $SourceRoot
        version_root = $VersionRoot
        reason = $_.Exception.Message
    }
}

$MigratedDatabase = $false
$MigratedImages = $false
$MigratedPublicationAssets = $false
$MigratedConfig = $false
$TargetDatabase = Join-Path $DataRoot "visual-director.db"
$LegacyDatabase = Join-Path $SourceRoot "apps\api\data\visual-director.db"
if ($MigrateLegacyData -and -not (Test-Path -LiteralPath $TargetDatabase) -and (Test-Path -LiteralPath $LegacyDatabase -PathType Leaf)) {
    Copy-Item -LiteralPath $LegacyDatabase -Destination $TargetDatabase
    $MigratedDatabase = $true
}

$TargetImages = Join-Path $DataRoot "image-assets"
$LegacyImages = Join-Path $SourceRoot "apps\api\data\image-assets"
if ($MigrateLegacyData -and -not (Test-Path -LiteralPath $TargetImages) -and (Test-Path -LiteralPath $LegacyImages -PathType Container)) {
    Copy-Item -LiteralPath $LegacyImages -Destination $TargetImages -Recurse
    $MigratedImages = $true
}

$TargetPublicationAssets = Join-Path $DataRoot "publication-assets"
$LegacyPublicationAssets = Join-Path $SourceRoot "apps\api\data\publication-assets"
if ($MigrateLegacyData -and -not (Test-Path -LiteralPath $TargetPublicationAssets) -and (Test-Path -LiteralPath $LegacyPublicationAssets -PathType Container)) {
    Copy-Item -LiteralPath $LegacyPublicationAssets -Destination $TargetPublicationAssets -Recurse
    $MigratedPublicationAssets = $true
}

$LegacyConfig = Join-Path $SourceRoot ".env.local"
if ($MigrateLegacyData -and -not (Test-Path -LiteralPath $ConfigFile) -and (Test-Path -LiteralPath $LegacyConfig -PathType Leaf)) {
    Copy-Item -LiteralPath $LegacyConfig -Destination $ConfigFile
    $MigratedConfig = $true
}
if (-not (Test-Path -LiteralPath $ConfigFile)) {
    $ExampleConfig = Join-Path $CopyRoot ".env.example"
    if (Test-Path -LiteralPath $ExampleConfig -PathType Leaf) {
        Copy-Item -LiteralPath $ExampleConfig -Destination $ConfigFile
    } else {
        New-Item -ItemType File -Path $ConfigFile | Out-Null
    }
}

$ApiDir = Join-Path $CopyRoot "apps\api"
$WebDir = Join-Path $CopyRoot "apps\web"
$BundledPython = Join-Path $CopyRoot "runtime\python\python.exe"
$VenvDir = Join-Path $ApiDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$PythonVersion = $null
$RuntimeMode = "unresolved"
$DependenciesInstalled = $false

if (Test-Path -LiteralPath $BundledPython -PathType Leaf) {
    try {
        $PythonVersion = (& $BundledPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
        & $BundledPython -c "import fastapi, PIL, uvicorn, visual_director, yaml"
        if ($LASTEXITCODE -ne 0) {
            Write-Failure "bundled_runtime_invalid" "The bundled Python runtime is incomplete." @{
                runtime = $BundledPython
            }
        }
    } catch {
        Write-Failure "bundled_runtime_invalid" "The bundled Python runtime could not be started." @{
            runtime = $BundledPython
            reason = $_.Exception.Message
        }
    }
    $RuntimeMode = "bundled_python"
    $DependenciesInstalled = $true
} elseif (-not $SkipDependencies) {
    if (-not (Test-Path -LiteralPath (Join-Path $ApiDir "pyproject.toml") -PathType Leaf)) {
        Write-Failure "project_layout_missing" "apps/api/pyproject.toml was not found." @{ root = $VersionRoot }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $WebDir "package.json") -PathType Leaf)) {
        Write-Failure "project_layout_missing" "apps/web/package.json was not found." @{ root = $VersionRoot }
    }

    $Python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $Python) {
        Write-Failure "python_not_found" "Python 3.11 or newer is required."
    }
    $PythonVersion = (& $Python.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
    $VersionParts = $PythonVersion.Split(".")
    if ([int]$VersionParts[0] -lt 3 -or ([int]$VersionParts[0] -eq 3 -and [int]$VersionParts[1] -lt 11)) {
        Write-Failure "python_version_unsupported" "Python 3.11 or newer is required." @{ detected = $PythonVersion }
    }

    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        & $Python.Source -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) {
            Write-Failure "venv_create_failed" "Could not create the Python virtual environment."
        }
    }
    & $VenvPython -m pip install --quiet --disable-pip-version-check -e $ApiDir
    if ($LASTEXITCODE -ne 0) {
        Write-Failure "python_install_failed" "Could not install the Visual Director API package."
    }
    $RuntimeMode = "system_python_venv"
    $DependenciesInstalled = $true
} else {
    $RuntimeMode = "dependencies_skipped"
}

$StaticWorkbench = Join-Path $WebDir "dist\index.html"
if (-not (Test-Path -LiteralPath $StaticWorkbench -PathType Leaf)) {
    Write-Failure "prebuilt_workbench_missing" "The release package does not contain the prebuilt workbench." @{
        expected = $StaticWorkbench
        action = "Download a complete tagged release or rebuild the workbench in CI. Normal installation never invokes npm or pnpm."
    }
}

$ProfileId = ''
if ($UserDataHome) {
    $ProfilePython = if (Test-Path -LiteralPath $BundledPython -PathType Leaf) { $BundledPython } else { (Get-Command python -ErrorAction Stop).Source }
    $ProfileRaw = & $ProfilePython (Join-Path $CopyRoot 'scripts\manage-user-profile.py') prepare --home $UserDataHome --install-root $InstallRoot
    $ProfileExit = $LASTEXITCODE
    try { $ProfileResult = (@($ProfileRaw) -join [Environment]::NewLine) | ConvertFrom-Json }
    catch { Write-Failure 'user_profile_invalid_output' 'The shared history helper returned invalid output.' }
    if ($ProfileExit -ne 0 -or -not $ProfileResult.ok) { Write-Failure $ProfileResult.error.code $ProfileResult.error.message $ProfileResult.error.details }
    $DataRoot = [string]$ProfileResult.profile.data_root
    $RuntimeRoot = [string]$ProfileResult.profile.runtime_root
    $ConfigFile = [string]$ProfileResult.profile.config_file
    $ProfileId = [string]$ProfileResult.profile.profile_id
}

if ($UseStage) {
    $ReplaceBackup = Join-Path $VersionsRoot ('.replace-' + [guid]::NewGuid().ToString('N'))
    Assert-ChildPath $VersionsRoot $ReplaceBackup
    $MovedExisting = $false
    try {
        if (Test-Path -LiteralPath $VersionRoot) {
            Move-WvdInstallDirectory $VersionRoot $ReplaceBackup
            $MovedExisting = $true
        }
        Move-WvdInstallDirectory $CopyRoot $VersionRoot
    } catch {
        if ($MovedExisting -and -not (Test-Path -LiteralPath $VersionRoot)) {
            Move-WvdInstallDirectory $ReplaceBackup $VersionRoot
        }
        Write-Failure 'version_activation_failed' 'Could not activate the verified package.' @{ version_root = $VersionRoot; reason = $_.Exception.Message }
    }
    if ($HasBundledRuntime) {
        $BundledPython = Join-Path $VersionRoot 'runtime\python\python.exe'
        $ProfilePython = $BundledPython
    }
}
} finally {
    if ($UseStage -and (Test-Path -LiteralPath $CopyRoot)) {
        Remove-Item -LiteralPath $CopyRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Copy-Item -LiteralPath (Join-Path $VersionRoot "scripts\persistent-launcher.ps1") -Destination $StableLauncher -Force
Copy-Item -LiteralPath (Join-Path $VersionRoot "scripts\persistent-launcher.cmd") -Destination $StableCmdLauncher -Force
Copy-Item -LiteralPath (Join-Path $VersionRoot "scripts\uninstall.ps1") -Destination $StableUninstaller -Force
$HostRegistration = Register-HostSkill -ApplicationRoot $VersionRoot -UserHomeOverride $HostHome
$WorkBuddyStatus = $HostRegistration.workbuddy_status
$InstalledAt = [DateTimeOffset]::UtcNow.ToString("o")
$Manifest = [ordered]@{
    schema_version = "persistent_install.v0.2"
    current_version = $Version
    previous_version = $PreviousVersion
    install_root = $InstallRoot
    physical_install_root = $InstallRoot
    user_data_home = $UserDataHome
    user_profile_id = $ProfileId
    data_mode = if ($UserDataHome) { 'shared_user' } else { 'isolated' }
    current_root = $VersionRoot
    data_root = $DataRoot
    config_file = $ConfigFile
    runtime_root = $RuntimeRoot
    launcher = $StableLauncher
    launcher_cmd = $StableCmdLauncher
    uninstaller = $StableUninstaller
    host_registration = $HostRegistration
    installed_at = $InstalledAt
}
if (-not $UserDataHome) {
    $Manifest.api_base = $Address.api_base
    $Manifest.web_base = $Address.web_base
}
$InstallHistory = [ordered]@{
    schema_version = "install_history.v0.1"
    last_version = $Version
    data_root = $DataRoot
    last_install_at = $InstalledAt
    last_uninstall_at = $null
}
try {
    Write-InstallJson $ManifestPath $Manifest
    Write-InstallJson $HistoryPath $InstallHistory
} catch {
    Write-Failure "install_metadata_write_failed" "Could not save the installation metadata." @{
        reason = $_.Exception.Message
        backup_root = $HostRegistration.backup_root
    }
}
if ($UserDataHome) {
    $ProfileRaw = & $ProfilePython (Join-Path $VersionRoot 'scripts\manage-user-profile.py') register --home $UserDataHome --install-root $InstallRoot
    $ProfileExit = $LASTEXITCODE
    $ProfileResult = (@($ProfileRaw) -join [Environment]::NewLine) | ConvertFrom-Json
    if ($ProfileExit -ne 0 -or -not $ProfileResult.ok) { Write-Failure 'shared_profile_registration_failed' 'Shared history registration failed; data was retained.' }
}
$VersionCleanup = Remove-OldVersionDirectories `
    -VersionsDirectory $VersionsRoot `
    -KeepVersions @($Version, $PreviousVersion) `
    -ProtectedSourceRoot $SourceRoot
$InstallWarnings = @()
if ($HostRegistration.backup_root) {
    $InstallWarnings += "host_skill_local_changes_backed_up"
    $InstallWarnings += "host_skill_backup: $($HostRegistration.backup_root)"
}
if ($WorkBuddyStatus -in @('preserved','not_synced')) { $InstallWarnings += "workbuddy_skill_$WorkBuddyStatus" }
if ($VersionCleanup.failed.Count -gt 0) {
    $InstallWarnings += "old_versions_cleanup_failed"
}
$RetainedVersions = @($Version)
if (-not [string]::IsNullOrWhiteSpace($PreviousVersion) -and $PreviousVersion -ne $Version) {
    $RetainedVersions += $PreviousVersion
}

@{
    ok = $true
    schema_version = "skill_install_result.v0.2"
    install_mode = "persistent"
    install_location = $Location
    version = $Version
    previous_version = $PreviousVersion
    install_root = $InstallRoot
    app_root = $VersionRoot
    data_root = $DataRoot
    config_file = $ConfigFile
    runtime_root = $RuntimeRoot
    launcher = $StableLauncher
    launcher_cmd = $StableCmdLauncher
    uninstaller = $StableUninstaller
    skill_root = $HostRegistration.generic_skill_root
    host_registration = $HostRegistration
    dependencies_installed = $DependenciesInstalled
    runtime_mode = $RuntimeMode
    python_version = $PythonVersion
    bundled_runtime = ($RuntimeMode -eq "bundled_python")
    production_workbench_built = (Test-Path -LiteralPath (Join-Path $WebDir "dist\index.html") -PathType Leaf)
    retained_versions = $RetainedVersions
    removed_versions = $VersionCleanup.removed
    warnings = $InstallWarnings
    migrated = @{
        database = $MigratedDatabase
        image_assets = $MigratedImages
        publication_assets = $MigratedPublicationAssets
        config = $MigratedConfig
    }
    legacy_data_migration_requested = [bool]$MigrateLegacyData
    next_action = "run_doctor"
} | ConvertTo-Json -Depth 6 -Compress
