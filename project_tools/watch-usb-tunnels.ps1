param(
    [Parameter(Mandatory = $true)][string]$AdbPath,
    [Parameter(Mandatory = $true)][string]$Serial
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $AdbPath)) { throw 'ADB executable not found' }
while ($true) {
    try {
        $devices = & $AdbPath devices 2>$null
        if ($devices -match ('^' + [regex]::Escape($Serial) + '\s+device\s*$')) {
            $mappings = (& $AdbPath -s $Serial reverse --list 2>$null) -join "`n"
            foreach ($port in @(8000, 8001, 8090)) {
                if ($mappings -notmatch "tcp:$port\s+tcp:$port(?:\s|$)") {
                    & $AdbPath -s $Serial reverse --no-rebind "tcp:$port" "tcp:$port" 2>$null
                }
            }
        }
    } catch {
        # USB disconnects and pending authorization are expected; retry after reconnect.
    }
    Start-Sleep -Seconds 5
}
