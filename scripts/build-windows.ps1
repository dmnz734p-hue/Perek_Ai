[CmdletBinding()]
param([string]$Python = 'python', [string]$Iscc = '', [string]$ModelBundle = '')
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Set-Location (Split-Path $PSScriptRoot -Parent)
if ($env:OS -ne 'Windows_NT') { throw 'Native Windows x64 build host is required' }
function CheckExit { if ($LASTEXITCODE -ne 0) { throw "Build step failed: $LASTEXITCODE" } }
& $Python -c "import sys,struct,importlib.metadata as m; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8; assert m.version('pyinstaller') == '6.11.1'"
CheckExit
if (!$Iscc) { $Iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
if (!(Test-Path $Iscc)) { throw 'Inno Setup 6.3.3 compiler required on build machine' }
$compiler = (Get-Item -LiteralPath $Iscc).VersionInfo
if ($compiler.FileMajorPart -ne 6 -or $compiler.FileMinorPart -ne 3 -or $compiler.FileBuildPart -ne 3) {
    throw 'Build requires pinned Inno Setup 6.3.3'
}
# Remove only generated output; a failed build cannot leave an older installer looking current.
foreach ($output in @('build','dist','release')) {
    if (Test-Path $output) { Remove-Item -Recurse -Force $output }
}
New-Item -ItemType Directory -Force release | Out-Null
& $Python -m unittest discover -s tests -v *> release/tests.txt
CheckExit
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
& $Python scripts/build_manifest.py --iscc $Iscc
CheckExit
& $Iscc installer/setup.iss
CheckExit
& $Python scripts/build_manifest.py --checksums
CheckExit
Get-Content release/SHA256SUMS.txt
