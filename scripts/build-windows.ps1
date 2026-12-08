[CmdletBinding()]
param([string]$Python = 'python', [string]$Iscc = '', [string]$ModelBundle = '')
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Set-Location (Split-Path $PSScriptRoot -Parent)
if ($env:OS -ne 'Windows_NT') { throw 'Native Windows x64 build host is required' }
# Clear only generated directories before any guard so a failed preflight has fresh evidence.
foreach ($output in @('build','dist','release')) {
    if (Test-Path $output) { Remove-Item -Recurse -Force $output }
}
New-Item -ItemType Directory -Force release | Out-Null
function CheckExit { if ($LASTEXITCODE -ne 0) { throw "Build step failed: $LASTEXITCODE" } }
if (!$Iscc) { $Iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
$encoding = New-Object Text.UTF8Encoding($false)
$diagnostic = [ordered]@{
    kind = 'native-compiler-preflight'
    platform = [Environment]::OSVersion.VersionString
    powershell = $PSVersionTable.PSVersion.ToString()
    required_engine_version = '6.3.3'
    compiler_path = $Iscc
    compiler_exists = (Test-Path -LiteralPath $Iscc)
    launcher_file_version = $null
    launcher_sha256 = $null
    engine_file_version = $null
    engine_sha256 = $null
    probe_exit_code = $null
    pin_verified = $false
}
if ($diagnostic.compiler_exists) {
    $diagnostic.launcher_file_version = (Get-Item -LiteralPath $Iscc).VersionInfo.FileVersion
    $diagnostic.launcher_sha256 = (Get-FileHash -LiteralPath $Iscc -Algorithm SHA256).Hash.ToLowerInvariant()
    $engine = Join-Path (Split-Path $Iscc -Parent) 'ISCmplr.dll'
    if (Test-Path -LiteralPath $engine) {
        $diagnostic.engine_file_version = (Get-Item -LiteralPath $engine).VersionInfo.FileVersion
        $diagnostic.engine_sha256 = (Get-FileHash -LiteralPath $engine -Algorithm SHA256).Hash.ToLowerInvariant()
    }
}
[IO.File]::WriteAllText((Join-Path (Get-Location) 'release/compiler-preflight.json'), ($diagnostic | ConvertTo-Json), $encoding)
if (!$diagnostic.compiler_exists) { throw 'Inno Setup 6.3.3 compiler required on build machine; see compiler-preflight.json' }
# ISCC.exe itself intentionally has resource FileVersion 0.0.0.0 in official6.3.3.
# Compile an output-disabled, payload-free probe and pin the loaded compiler engine.
$probe = Join-Path (Get-Location) 'release/compiler-probe.iss'
$probeSource = @'
[Setup]
AppName=PEREKUP Compiler Probe
AppVersion=0.0.0
DefaultDirName={localappdata}\Programs\PerekupCompilerProbe
PrivilegesRequired=lowest
Output=no
Uninstallable=no
'@
[IO.File]::WriteAllText($probe, $probeSource, $encoding)
$probeOutput = (& $Iscc '/O-' $probe 2>&1 | Out-String)
$diagnostic.probe_exit_code = $LASTEXITCODE
$diagnostic.pin_verified = ($diagnostic.probe_exit_code -eq 0 -and $probeOutput -match '(?m)^Compiler engine version:\s+Inno Setup\s+6\.3\.3\s*$')
[IO.File]::WriteAllText((Join-Path (Get-Location) 'release/compiler-probe.txt'), $probeOutput, $encoding)
[IO.File]::WriteAllText((Join-Path (Get-Location) 'release/compiler-preflight.json'), ($diagnostic | ConvertTo-Json), $encoding)
Write-Output $probeOutput
if (!$diagnostic.pin_verified) { throw 'Build requires actual Inno Setup compiler engine6.3.3; see compiler-preflight.json/compiler-probe.txt' }
& $Python -c "import sys,struct,importlib.metadata as m; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8; assert m.version('pyinstaller') == '6.11.1'"
CheckExit
& $Python -m unittest discover -s tests -v 2>&1 | Tee-Object -FilePath release/tests.txt
$unitExit = $LASTEXITCODE
if ($unitExit -ne 0) { throw "Unit tests failed with exit code $unitExit; see release/tests.txt" }
& $Python -m PyInstaller --clean --noconfirm --onedir --windowed --name PerekupAI run.py
CheckExit
if ($ModelBundle) {
    & $Python scripts/build_manifest.py --stage-model-bundle $ModelBundle
    CheckExit
}
# The windowed executable writes its report to disk; no console is required.
$smokeReport = Join-Path (Get-Location) 'release/frozen-smoke.json'
$process = Start-Process -FilePath 'dist/PerekupAI/PerekupAI.exe' -ArgumentList @('--self-check', "`"$smokeReport`"") -PassThru
if (!$process.WaitForExit(60000)) { $process.Kill(); throw 'Frozen self-check timed out' }
$process.Refresh()
if ($process.ExitCode -ne 0 -or !(Test-Path $smokeReport)) { throw 'Frozen self-check failed' }
$report = Get-Content -Raw $smokeReport | ConvertFrom-Json
if (!$report.passed -or !$report.frozen) { throw 'Self-check was not run in frozen application' }
# Actual Tk widgets, synthetic data and clean shutdown; no model/VK/marketplace calls.
$guiReport = Join-Path (Get-Location) 'release/frozen-gui-smoke.json'
$guiProcess = Start-Process -FilePath 'dist/PerekupAI/PerekupAI.exe' -ArgumentList @('--gui-check', "`"$guiReport`"") -PassThru
if (!$guiProcess.WaitForExit(60000)) {
    if ($PSVersionTable.PSVersion.Major -ge 7) { $guiProcess.Kill($true) }
    else { & "$env:WINDIR\System32\taskkill.exe" /PID $guiProcess.Id /T /F | Out-Null }
    throw 'Frozen GUI check exceeded60 seconds; owned process tree stopped'
}
$guiProcess.Refresh()
if ($guiProcess.ExitCode -ne 0 -or !(Test-Path -LiteralPath $guiReport)) { throw 'Frozen GUI check failed; inspect frozen-gui-smoke.json if present' }
$gui = Get-Content -Raw -LiteralPath $guiReport | ConvertFrom-Json
if (!$gui.passed -or !$gui.frozen -or !$gui.synthetic_data_only -or $gui.kind -ne 'isolated-actual-gui-smoke') {
    throw 'Frozen actual GUI smoke did not pass its isolated application checks'
}
& $Python scripts/build_manifest.py --iscc $Iscc
CheckExit
& $Iscc installer/setup.iss
CheckExit
& $Python scripts/build_manifest.py --checksums
CheckExit
Get-Content release/SHA256SUMS.txt
