<# Engineering-only installer lifecycle on a disposable native Windows machine. #>
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$Iscc = '',
    [switch]$DisposableTestMachine
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
# GetRelativePath/TrimEndingDirectorySeparator require the .NET runtime in pwsh.
# Refuse Windows PowerShell 5.1 before creating fixtures or touching registry/data.
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'Installer lifecycle tests require PowerShell 7 (pwsh); no test data was created' }
$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo
if ($env:OS -ne 'Windows_NT' -or ![Environment]::Is64BitProcess) { throw 'Native Windows x64 process required' }
if ($env:CI -ne 'true' -and !$DisposableTestMachine) { throw 'Use an isolated disposable test machine, then pass -DisposableTestMachine' }
if (!$Iscc) { $Iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
if (!(Test-Path -LiteralPath $Iscc)) { throw 'Actual Inno Setup compiler required' }
if (!(Test-Path -LiteralPath 'dist/PerekupAI/PerekupAI.exe')) { throw 'Build the engineering application first' }
$evidence = Join-Path $repo 'release/lifecycle'
if (Test-Path -LiteralPath $evidence) { throw 'Lifecycle evidence already exists; preserve it before a new build' }
[void](New-Item -ItemType Directory -Path $evidence)
$identifier = [Guid]::NewGuid().ToString('N')
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('PerekupLifecycle-' + $identifier)
[void](New-Item -ItemType Directory -Path $fixture)
[IO.File]::WriteAllText((Join-Path $fixture '.perekup-lifecycle-fixture'), 'PEREKUP_SYNTHETIC_LIFECYCLE_FIXTURE_V1')
$installDir = Join-Path $fixture 'Installed Application'
$fixtureHashes = Join-Path $evidence 'synthetic-data-sha256.json'
$appId = 'PerekupAIProLifecycle-' + $identifier
$registryKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\' + $appId + '_is1'
$steps = [System.Collections.Generic.List[string]]::new()
$passed = $false
$failure = $null
$deliveryHash = $null
$deliveryData = $null
$deliveryDataSnapshot = $null

function Delivery-DataSnapshot {
    return (@(Get-ChildItem -LiteralPath $deliveryData -Recurse -File | Sort-Object FullName | ForEach-Object {
        [ordered]@{path = [IO.Path]::GetRelativePath($deliveryData, $_.FullName); sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash}
    }) | ConvertTo-Json -Compress)
}
function Verify-DeliveryData([string]$Stage) {
    if ((Delivery-DataSnapshot) -cne $deliveryDataSnapshot) { throw 'Actual synthetic default data directory changed' }
    $steps.Add('preserved-default-synthetic-data:' + $Stage)
}

function Invoke-Native([string]$File, [string[]]$Arguments, [switch]$ExpectFailure) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -PassThru
    if (!$process.WaitForExit(60000)) {
        if ($PSVersionTable.PSVersion.Major -ge 7) { $process.Kill($true) }
        else { & "$env:WINDIR\System32\taskkill.exe" /PID $process.Id /T /F | Out-Null }
        throw 'Lifecycle process exceeded60 seconds; owned process tree stopped'
    }
    $process.Refresh()
    if ($ExpectFailure) {
        if ($process.ExitCode -eq 0) { throw 'Expected installer/uninstaller refusal did not occur' }
    } elseif ($process.ExitCode -ne 0) { throw "Lifecycle process failed with exit code $($process.ExitCode)" }
}
function Verify-Data([string]$Stage) {
    & $Python scripts/build_fixture.py verify --root $fixture --evidence $fixtureHashes
    if ($LASTEXITCODE -ne 0) { throw "User data changed at stage: $Stage" }
    $steps.Add('preserved-data:' + $Stage)
}
function Invoke-InstalledSmoke([string]$Stage) {
    $reportPath = Join-Path $evidence ($Stage + '-installed-smoke.json')
    $previous = $env:LOCALAPPDATA
    try {
        # Even an accidental new use of LOCALAPPDATA in self-check cannot open owner data.
        $env:LOCALAPPDATA = Join-Path $fixture 'UserData'
        Invoke-Native (Join-Path $installDir 'PerekupAI.exe') @('--self-check', ('"' + $reportPath + '"'))
    } finally { $env:LOCALAPPDATA = $previous }
    $smoke = Get-Content -Raw -LiteralPath $reportPath | ConvertFrom-Json
    if (!$smoke.passed -or !$smoke.frozen) { throw 'Installed frozen executable smoke did not pass' }
    $steps.Add('installed-frozen-smoke:' + $Stage)
    if ($Stage -in @('install','reinstall','delivery-install')) {
        $guiPath = Join-Path $evidence ($Stage + '-installed-gui-smoke.json')
        $previous = $env:LOCALAPPDATA
        try {
            $env:LOCALAPPDATA = Join-Path $fixture 'UserData'
            Invoke-Native (Join-Path $installDir 'PerekupAI.exe') @('--gui-check', ('"' + $guiPath + '"'))
        } finally { $env:LOCALAPPDATA = $previous }
        $gui = Get-Content -Raw -LiteralPath $guiPath | ConvertFrom-Json
        if (!$gui.passed -or !$gui.frozen -or !$gui.synthetic_data_only -or $gui.kind -ne 'isolated-actual-gui-smoke') {
            throw 'Installed actual GUI smoke did not pass its isolated application checks'
        }
        $steps.Add('installed-actual-gui-smoke:' + $Stage)
        Verify-Data ($Stage + '-after-gui')
    }
}
function Install-TestVersion([string]$Version, [string]$Stage) {
    $installer = Join-Path $evidence ('Lifecycle-' + $Version + '-Setup.exe')
    Invoke-Native $Iscc @('/Qp', ('/O"' + $evidence + '"'), ('/DMyAppId=' + $appId),
        ('/DMyAppVersion=' + $Version), ('/DMyOutputBase=Lifecycle-' + $Version + '-Setup'),
        '/DLifecycleTest=1', 'installer/setup.iss')
    Invoke-Native $installer @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS', '/TASKS=""',
        ('/DIR="' + $installDir + '"'), ('/LOG="' + (Join-Path $evidence ($Stage + '.log')) + '"'))
    $installed = Get-ItemProperty -LiteralPath $registryKey
    if ($installed.DisplayVersion -ne $Version) { throw 'Installed registry version mismatch' }
    $steps.Add('install:' + $Version)
    Verify-Data $Stage
    Invoke-InstalledSmoke $Stage
}
function Uninstall-TestVersion([string]$Stage) {
    $uninstallLog = Join-Path $evidence ($Stage + '.log')
    Invoke-Native (Join-Path $installDir 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
        ('/LOG="' + $uninstallLog + '"'))
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (((Test-Path -LiteralPath (Join-Path $installDir 'PerekupAI.exe')) -or (Test-Path -LiteralPath $registryKey)) -and $timer.Elapsed.TotalSeconds -lt 10) {
        Start-Sleep -Milliseconds 200
    }
    if ((Test-Path -LiteralPath (Join-Path $installDir 'PerekupAI.exe')) -or (Test-Path -LiteralPath $registryKey)) {
        throw 'Uninstall left the application executable or uninstall registry entry'
    }
    # Inno's launcher may return while its temporary child still finalizes.
    # Removed EXE/registry alone is not completion. Require the pinned compiler's
    # terminal success record AND exclusive access after its logger closes.
    $timer.Restart()
    $logComplete = $false
    while (!$logComplete -and $timer.Elapsed.TotalSeconds -lt 20) {
        $stream = $null
        $reader = $null
        try {
            $stream = [IO.File]::Open($uninstallLog, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::None)
            $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8, $true)
            $text = $reader.ReadToEnd()
            $logComplete = ($text -match 'Uninstallation process succeeded\.' -and $text -match 'Log closed\.\s*$')
        } catch [IO.IOException] {
            # The owned child still holds the log or has not created it yet.
        } finally {
            if ($reader) { $reader.Dispose() }
            elseif ($stream) { $stream.Dispose() }
        }
        if (!$logComplete) { Start-Sleep -Milliseconds 100 }
    }
    if (!$logComplete) { throw 'Uninstaller did not finalize and close its success log' }
    $steps.Add('uninstaller-log-closed:' + $Stage)
    $steps.Add('uninstall:' + $Stage)
    Verify-Data $Stage
}
try {
    & $Python scripts/build_fixture.py seed --root $fixture --evidence $fixtureHashes
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic fixture initialization failed' }
    Install-TestVersion '0.3.0' 'install'
    Install-TestVersion '0.3.1' 'upgrade'
    # This intentionally targets a synthetic data directory, never the owner's directory.
    $unsafeDir = Join-Path $fixture 'UserData/PerekupAI'
    Invoke-Native (Join-Path $evidence 'Lifecycle-0.3.1-Setup.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS',
        ('/DIR="' + $unsafeDir + '"'), ('/LOG="' + (Join-Path $evidence 'rejected-data-directory.log') + '"')) -ExpectFailure
    Verify-Data 'rejected-data-directory'
    $steps.Add('rejected-data-directory')
    $junction = Join-Path $fixture 'JunctionToSyntheticData'
    [void](New-Item -ItemType Junction -Path $junction -Value (Join-Path $fixture 'UserData'))
    try {
        Invoke-Native (Join-Path $evidence 'Lifecycle-0.3.1-Setup.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS',
            ('/DIR="' + (Join-Path $junction 'UnsafeApp') + '"'), ('/LOG="' + (Join-Path $evidence 'rejected-junction.log') + '"')) -ExpectFailure
        Verify-Data 'rejected-junction'
        $steps.Add('rejected-junction')
    } finally { [IO.Directory]::Delete($junction) }
    # Hold the same kernel mutex as the desktop session to verify both guards.
    $created = $false
    $mutex = [Threading.Mutex]::new($true, 'Local\PerekupAIPro.App', [ref]$created)
    try {
        if (!$created) { throw 'Existing PEREKUP process detected; use a disposable machine with the application closed' }
        Invoke-Native (Join-Path $evidence 'Lifecycle-0.3.1-Setup.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS',
            ('/DIR="' + $installDir + '"'), ('/LOG="' + (Join-Path $evidence 'rejected-running-app-install.log') + '"')) -ExpectFailure
        Invoke-Native (Join-Path $installDir 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
            ('/LOG="' + (Join-Path $evidence 'rejected-running-app-uninstall.log') + '"')) -ExpectFailure
        if (!(Test-Path -LiteralPath (Join-Path $installDir 'PerekupAI.exe')) -or !(Test-Path -LiteralPath $registryKey)) {
            throw 'Running-application guard changed the installed application'
        }
        Verify-Data 'rejected-running-app'
        $steps.Add('rejected-running-app-install-and-uninstall')
    } finally {
        if ($created) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
    Uninstall-TestVersion 'first-uninstall'
    Install-TestVersion '0.3.1' 'reinstall'
    Uninstall-TestVersion 'final-uninstall'
    # Test the exact downloadable installer too, including its production AppId.
    # Never touch a pre-existing installation or data directory.
    $delivery = Join-Path $repo 'release/PEREKUP-AI-PRO-Engineering-Setup.exe'
    $registryKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PerekupAIPro_is1'
    foreach ($key in @($registryKey,
        'HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\PerekupAIPro_is1',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PerekupAIPro_is1',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\PerekupAIPro_is1')) {
        if (Test-Path -LiteralPath $key) { throw 'Exact delivery test refuses a pre-existing production installation' }
    }
    $defaultData = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'PerekupAI'
    if (Test-Path -LiteralPath $defaultData) { throw 'Exact delivery test refuses a pre-existing production data directory' }
    if (!(Test-Path -LiteralPath $delivery)) { throw 'Exact delivery installer missing' }
    if (Get-ChildItem -Path (Join-Path $repo 'release/PEREKUP-AI-PRO-Engineering-Setup-*.bin')) {
        throw 'Engineering delivery must be a single self-contained EXE'
    }
    $deliveryHash = (Get-FileHash -LiteralPath $delivery -Algorithm SHA256).Hash.ToLowerInvariant()
    Copy-Item -LiteralPath (Join-Path $fixture 'UserData/PerekupAI') -Destination $defaultData -Recurse
    $deliveryData = $defaultData
    [IO.File]::WriteAllText((Join-Path $deliveryData '.perekup-ci-synthetic'), $identifier)
    $deliveryDataSnapshot = Delivery-DataSnapshot
    [IO.File]::WriteAllText((Join-Path $evidence 'default-synthetic-data-sha256.json'), $deliveryDataSnapshot)
    $installDir = Join-Path $fixture 'Exact Delivery Application'
    Invoke-Native $delivery @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS', '/TASKS=""',
        ('/GROUP="PerekupCI-' + $identifier + '"'), ('/DIR="' + $installDir + '"'),
        ('/LOG="' + (Join-Path $evidence 'delivery-install.log') + '"'))
    $installed = Get-ItemProperty -LiteralPath $registryKey
    if ($installed.DisplayVersion -ne '0.3.0' -or
        [IO.Path]::TrimEndingDirectorySeparator($installed.InstallLocation) -ne $installDir) {
        throw 'Exact delivery registry version or location mismatch'
    }
    if ((Get-FileHash -LiteralPath (Join-Path $installDir 'PerekupAI.exe')).Hash -ne
        (Get-FileHash -LiteralPath (Join-Path $repo 'dist/PerekupAI/PerekupAI.exe')).Hash) {
        throw 'Exact delivery installed payload differs from tested frozen executable'
    }
    $steps.Add('exact-delivery-installer-installed')
    Verify-DeliveryData 'install'
    Invoke-InstalledSmoke 'delivery-install'
    Verify-DeliveryData 'gui-close'
    Uninstall-TestVersion 'delivery-uninstall'
    Verify-DeliveryData 'uninstall'
    if ((Get-FileHash -LiteralPath $delivery -Algorithm SHA256).Hash.ToLowerInvariant() -ne $deliveryHash) {
        throw 'Exact delivery installer changed during validation'
    }
    $steps.Add('exact-delivery-installer-sha256-unchanged')
    $passed = $true
} catch { $failure = $_.Exception.Message }
finally {
    $result = [ordered]@{
        kind = 'engineering-installer-lifecycle'; product_accepted = $false; passed = $passed
        at_utc = [DateTime]::UtcNow.ToString('o'); platform = [Environment]::OSVersion.VersionString
        steps = @($steps.ToArray()); failure = $failure
        synthetic_data_only = $true
        exact_installer_sha256 = $deliveryHash
        not_tested = @('Windows 10/11 acceptance','older release schema migration','rollback after failed binary replacement',
            'real owner database','GUI acceptance','models','live integrations','VK','168-hour stability')
    }
    $encoding = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText((Join-Path $evidence 'result.json'), ($result | ConvertTo-Json -Depth 6), $encoding)
    if ($passed) {
        if ($deliveryData -and (Get-Content -Raw -LiteralPath (Join-Path $deliveryData '.perekup-ci-synthetic')) -ceq $identifier) {
            Remove-Item -LiteralPath $deliveryData -Recurse -Force
        }
        # Delete only the private random fixture which still has our exact marker.
        if ((Get-Content -Raw -LiteralPath (Join-Path $fixture '.perekup-lifecycle-fixture')).Trim() -eq 'PEREKUP_SYNTHETIC_LIFECYCLE_FIXTURE_V1') {
            Remove-Item -LiteralPath $fixture -Recurse -Force
        }
    }
}
if (!$passed) { throw "Lifecycle test failed. Evidence: $evidence. Private fixture retained at $fixture. $failure" }
Write-Output 'Engineering installer lifecycle checks passed; this is not product acceptance.'
