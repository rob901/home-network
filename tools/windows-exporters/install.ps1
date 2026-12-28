# Installs or updates the stats exporters on the Windows PC. Run it from the
# laptop with `make windows` (versions: ansible/inventory/group_vars/all/monitoring.yml).
#   windows_exporter     CPU, memory, disks, network, uptime + text files (port 9182)
#   nvidia_gpu_exporter  the graphics card, read from NVIDIA's driver (port 9835)
# Both run as Windows services from boot. The firewall lets only the Mac mini
# (Prometheus) reach them. Safe to run again: what is current is left alone.
param(
    [Parameter(Mandatory)][string]$WindowsExporter,
    [Parameter(Mandatory)][string]$GpuExporter,
    [Parameter(Mandatory)][string]$Reader,
    [int]$WindowsPort = 9182,
    [int]$GpuPort = 9835
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'

# Other programs' stats: any *.prom file here is read along with the rest.
$TextDir = 'C:\ProgramData\homenet\textfile'
$GpuDir = Join-Path $env:ProgramFiles 'nvidia_gpu_exporter'
$Collectors = 'cpu,logical_disk,memory,net,os,system,textfile,time'

function Get-Release($repo, $tag, $file, $sums) {
    # Download one release file and check it against the release's checksums.
    $base = "https://github.com/$repo/releases/download/$tag"
    $dir = Join-Path $env:TEMP ("homenet-" + [guid]::NewGuid())
    New-Item -ItemType Directory $dir | Out-Null
    $path = Join-Path $dir $file
    Invoke-WebRequest -UseBasicParsing "$base/$file" -OutFile $path
    Invoke-WebRequest -UseBasicParsing "$base/$sums" -OutFile "$path.sums"
    $line = Get-Content "$path.sums" | Where-Object { ($_ -split '\s+')[1] -eq $file }
    $want = ($line -split '\s+')[0]
    $have = (Get-FileHash $path -Algorithm SHA256).Hash
    if (-not $want -or $want -ne $have) { throw "$file does not match its published checksum" }
    return $path
}

function Get-RunningVersion($port, $metric) {
    try {
        $text = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 10 "http://127.0.0.1:$port/metrics").Content
        if ($text -match "(?m)^$metric\{[^}]*[ ,{]version=""v?([^""]+)""") { return $Matches[1] }
    } catch { }
    return ''
}

New-Item -ItemType Directory -Force $TextDir | Out-Null

# --- firewall first, so the ports are never open to anyone else
foreach ($r in @(@{ n = 'homenet windows_exporter'; p = $WindowsPort }, @{ n = 'homenet nvidia_gpu_exporter'; p = $GpuPort })) {
    Get-NetFirewallRule -DisplayName $r.n -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $r.n -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $r.p -RemoteAddress $Reader -Profile Any | Out-Null
}
"firewall: ports $WindowsPort and $GpuPort open to $Reader only"

# --- windows_exporter (MSI)
if ((Get-RunningVersion $WindowsPort 'windows_exporter_build_info') -eq $WindowsExporter) {
    "windows_exporter ${WindowsExporter}: already installed"
} else {
    $msi = Get-Release 'prometheus-community/windows_exporter' "v$WindowsExporter" "windows_exporter-$WindowsExporter-amd64.msi" 'sha256sums.txt'
    $log = "$msi.log"
    $p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList @(
        '/i', "`"$msi`"", '/qn', '/norestart', '/l*v', "`"$log`"", 'RESET_SETTINGS=1',
        "ENABLED_COLLECTORS=$Collectors", "LISTEN_PORT=$WindowsPort", "TEXTFILE_DIRS=$TextDir")
    if ($p.ExitCode -notin 0, 3010) { throw "windows_exporter setup failed ($($p.ExitCode)), log: $log" }
    Remove-Item -Recurse (Split-Path $msi)
    "windows_exporter ${WindowsExporter}: installed"
}

# --- nvidia_gpu_exporter (one exe that installs itself as a service)
if ((Get-RunningVersion $GpuPort 'nvidia_gpu_exporter_build_info') -eq $GpuExporter) {
    "nvidia_gpu_exporter ${GpuExporter}: already installed"
} else {
    $zip = Get-Release 'utkuozdemir/nvidia_gpu_exporter' "v$GpuExporter" "nvidia_gpu_exporter_${GpuExporter}_windows_x86_64.zip" 'checksums.txt'
    $new = Join-Path (Split-Path $zip) 'new'
    Expand-Archive $zip $new
    Stop-Service nvidia_gpu_exporter -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force $GpuDir | Out-Null
    Copy-Item (Join-Path $new 'nvidia_gpu_exporter.exe') $GpuDir -Force
    $exe = Join-Path $GpuDir 'nvidia_gpu_exporter.exe'
    # It logs to stderr, which PowerShell would treat as an error.
    $p = Start-Process $exe -Wait -PassThru -NoNewWindow -ArgumentList 'install', "--web.listen-address=:$GpuPort"
    if ($p.ExitCode -ne 0) { throw "nvidia_gpu_exporter install failed ($($p.ExitCode))" }
    # Runs with few rights instead of as the system account.
    sc.exe config nvidia_gpu_exporter obj= 'NT AUTHORITY\LocalService' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'could not set the nvidia_gpu_exporter service account' }
    Start-Service nvidia_gpu_exporter
    Remove-Item -Recurse (Split-Path $zip)
    "nvidia_gpu_exporter ${GpuExporter}: installed"
}

# --- both answer, with the version asked for
Start-Sleep 3
$ok = $true
foreach ($c in @(@('windows_exporter', $WindowsPort, $WindowsExporter), @('nvidia_gpu_exporter', $GpuPort, $GpuExporter))) {
    $v = Get-RunningVersion $c[1] "$($c[0])_build_info"
    "check: $($c[0]) answers with version '$v'"
    if ($v -ne $c[2]) { $ok = $false }
}
if (-not $ok) { throw 'an exporter is not answering as expected' }
