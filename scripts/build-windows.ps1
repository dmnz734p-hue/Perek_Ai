$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function CheckExit { if ($LASTEXITCODE -ne 0) { throw "Build step failed: $LASTEXITCODE" } }
python -m unittest discover -s tests -v
CheckExit
python -m PyInstaller --clean --noconfirm --onedir --windowed --name PerekupAI run.py
CheckExit
$iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (!(Test-Path $iscc)) { throw 'Inno Setup 6 compiler required on build machine' }
& $iscc installer/setup.iss
CheckExit
Get-ChildItem release -File | Where-Object Extension -in '.exe','.bin' | Get-FileHash -Algorithm SHA256 | Format-Table -AutoSize
