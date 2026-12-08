[CmdletBinding()]
param([int]$Port = 8091)

$ErrorActionPreference = 'SilentlyContinue'
$allowed = @('mediamtx', 'glasses-telemetry', 'glasses-relay')
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Any, $Port)
$listener.Start()
Write-Host "Makers Lab service control listening on port $Port"

function Write-Response($Client, [int]$Status, $Payload) {
    $json = $Payload | ConvertTo-Json -Compress -Depth 5
    $body = [Text.Encoding]::UTF8.GetBytes($json)
    $reason = if ($Status -eq 200) { 'OK' } elseif ($Status -eq 400) { 'Bad Request' } elseif ($Status -eq 404) { 'Not Found' } else { 'Error' }
    $head = "HTTP/1.1 $Status $reason`r`nContent-Type: application/json; charset=utf-8`r`nContent-Length: $($body.Length)`r`nConnection: close`r`n`r`n"
    $headBytes = [Text.Encoding]::ASCII.GetBytes($head)
    $stream = $Client.GetStream()
    $stream.Write($headBytes, 0, $headBytes.Length)
    $stream.Write($body, 0, $body.Length)
    $stream.Close()
    $Client.Close()
}

try {
    while ($true) {
        $client = $listener.AcceptTcpClient()
        try {
            $reader = [IO.StreamReader]::new($client.GetStream())
            $requestLine = $reader.ReadLine()
            while (($line = $reader.ReadLine()) -ne $null -and $line -ne '') { }
            $parts = $requestLine -split ' '
            $method = $parts[0]
            $path = $parts[1].Split('?', 2)[0].Trim('/') -split '/'
            if ($method -eq 'GET' -and ($path -join '/') -eq 'api/services') {
                $services = @{}
                foreach ($name in $allowed) {
                    $state = (& docker inspect -f '{{.State.Status}}' $name 2>$null | Select-Object -First 1)
                    $services[$name] = if ($state) { $state.Trim() } else { 'missing' }
                }
                Write-Response $client 200 @{ services = $services }
            } elseif ($method -eq 'POST' -and $path.Count -eq 4 -and $path[0] -eq 'api' -and $path[1] -eq 'services') {
                $name = $path[2]
                $action = $path[3]
                if ($name -notin $allowed -or $action -notin @('start', 'stop')) {
                    Write-Response $client 400 @{ error = 'Only start/stop for registered services is allowed.' }
                } else {
                    & docker $action $name 2>$null | Out-Null
                    if ($LASTEXITCODE -ne 0) {
                        Write-Response $client 500 @{ error = "Could not $action $name." }
                    } else {
                        Write-Response $client 200 @{ service = $name; action = $action; status = 'requested' }
                    }
                }
            } else {
                Write-Response $client 404 @{ error = 'Not found.' }
            }
        } catch {
            try { Write-Response $client 500 @{ error = $_.Exception.Message } } catch { }
        }
    }
} finally {
    $listener.Stop()
}
