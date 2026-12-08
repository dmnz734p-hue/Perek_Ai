<# Read-only Windows inventory. No network, installation, elevation, serial numbers or credentials. #>
[CmdletBinding()]
param(
    [string]$OutputPath = (Join-Path (Get-Location) 'perekup-windows-inventory.json'),
    [switch]$SkipNvidiaSmi
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($env:OS -ne 'Windows_NT') { throw 'Run this inventory on the target Windows computer' }
# Refuse to overwrite any existing file, including application data.
if (Test-Path -LiteralPath $OutputPath) { throw 'Output already exists; choose a new OutputPath' }
$problems = [System.Collections.Generic.List[string]]::new()
function Read-Cim([string]$ClassName) {
    try { @(Get-CimInstance -ClassName $ClassName -ErrorAction Stop) }
    catch { $problems.Add("CIM unavailable: $ClassName"); @() }
}
$os = @(Read-Cim 'Win32_OperatingSystem')
$systems = @(Read-Cim 'Win32_ComputerSystem')
$cpu = @(Read-Cim 'Win32_Processor')
$gpu = @(Read-Cim 'Win32_VideoController')
$disks = @(Read-Cim 'Win32_LogicalDisk')
$osFacts = $null
if ($os.Count -gt 0) {
    $osFacts = [ordered]@{
        caption = $os[0].Caption; version = $os[0].Version; build = $os[0].BuildNumber
        architecture = $os[0].OSArchitecture
        visible_ram_bytes = [uint64]$os[0].TotalVisibleMemorySize * 1024
    }
}
$systemFacts = $null
if ($systems.Count -gt 0) {
    $systemFacts = [ordered]@{
        manufacturer = $systems[0].Manufacturer; model = $systems[0].Model
        physical_ram_bytes = [uint64]$systems[0].TotalPhysicalMemory
    }
}
$nvidia = [ordered]@{ status = 'not-found'; values = @(); units = 'memory.total in MiB' }
if ($SkipNvidiaSmi) { $nvidia.status = 'skipped' }
else {
    $command = Get-Command 'nvidia-smi.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) {
        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = New-Object System.Diagnostics.ProcessStartInfo
        $process.StartInfo.FileName = $command.Source
        $process.StartInfo.Arguments = '--query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits'
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.CreateNoWindow = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        try {
            [void]$process.Start()
            if (!$process.WaitForExit(10000)) {
                $process.Kill()
                $nvidia.status = 'timeout'
            } elseif ($process.ExitCode -ne 0) {
                $nvidia.status = 'command-failed'
            } else {
                $nvidia.status = 'observed'
                # CSV strings are preserved exactly; no inferred usable/free VRAM claim.
                $nvidia.values = @($process.StandardOutput.ReadToEnd().Trim() -split '\r?\n' | Where-Object { $_ })
            }
        } catch { $nvidia.status = 'unavailable' }
        finally { $process.Dispose() }
    }
}
$facts = [ordered]@{
    kind = 'read-only-target-inventory'
    collected_at_utc = [DateTime]::UtcNow.ToString('o')
    os = $osFacts; system = $systemFacts
    process_is_64_bit = [Environment]::Is64BitProcess
    os_is_64_bit = [Environment]::Is64BitOperatingSystem
    powershell = $PSVersionTable.PSVersion.ToString()
    cpu = @($cpu | ForEach-Object { [ordered]@{
        name = $_.Name; cores = $_.NumberOfCores; logical_processors = $_.NumberOfLogicalProcessors
        max_clock_mhz = $_.MaxClockSpeed
    } })
    gpu = @($gpu | ForEach-Object { [ordered]@{
        name = $_.Name; adapter_ram_bytes_reported = $_.AdapterRAM; driver_version = $_.DriverVersion
    } })
    gpu_ram_caveat = 'Win32_VideoController.AdapterRAM is uint32 and may be truncated/wrong above 4 GiB; not a verified VRAM capacity. Use observed nvidia-smi output where available.'
    fixed_disks = @($disks | Where-Object { $_.DriveType -eq 3 } | ForEach-Object { [ordered]@{
        drive = $_.DeviceID; size_bytes = $_.Size; free_bytes = $_.FreeSpace
    } })
    nvidia_smi = $nvidia
    problems = @($problems.ToArray())
    not_verified = @('model inference or speed','model compatibility','thermal stability','Windows application installation','VK or marketplace access','168-hour stability')
}
$json = $facts | ConvertTo-Json -Depth 8
$encoding = New-Object System.Text.UTF8Encoding($false)
$stream = New-Object System.IO.FileStream($OutputPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
try {
    $writer = New-Object System.IO.StreamWriter($stream, $encoding)
    try { $writer.Write($json) } finally { $writer.Dispose() }
} finally { $stream.Dispose() }
Write-Output 'Read-only inventory saved. Review the JSON before sharing it.'
