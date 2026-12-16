[CmdletBinding()]
param(
    [string]$SinkName = 'DBOD02',
    [int]$DevToolsPort = 0,
    [int]$DiscoverySeconds = 20,
    [switch]$Sample,
    [string]$HtmlPath,
    [string]$FilePath,
    [string]$Url
)

$ErrorActionPreference = 'Stop'

$sampleHtml = @'
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Makers Lab</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  html, body { width: 100%; height: 100%; margin: 0; overflow: hidden; }
  body {
    display: grid; place-items: center; color: #f7fbff;
    font-family: "Segoe UI", Arial, sans-serif;
    background: #07111f;
  }
  body::before, body::after {
    content: ""; position: fixed; inset: -25%; z-index: -1;
    background: radial-gradient(circle at 20% 25%, #00d4ff55, transparent 34%),
                radial-gradient(circle at 80% 70%, #8c52ff66, transparent 38%);
    animation: drift 14s ease-in-out infinite alternate;
  }
  body::after { background: radial-gradient(circle at 75% 20%, #ff4ecd44, transparent 30%); animation-duration: 18s; animation-direction: alternate-reverse; }
  main { text-align: center; padding: 5vw; animation: appear 1.2s ease-out both; }
  h1 { margin: 0; font-size: clamp(3rem, 9vw, 9rem); letter-spacing: .02em; font-weight: 700; }
  .underline { height: .45rem; margin: 2.5rem auto 0; width: min(58vw, 42rem); border-radius: 99px; background: linear-gradient(90deg, #00d4ff, #8c52ff, #ff4ecd); transform-origin: left; animation: grow 1.4s .45s ease-out both; }
  @keyframes appear { from { opacity: 0; transform: translateY(24px) scale(.98); } to { opacity: 1; transform: none; } }
  @keyframes grow { from { transform: scaleX(0); opacity: 0; } to { transform: scaleX(1); opacity: 1; } }
  @keyframes drift { from { transform: translate3d(-3%, -2%, 0) scale(1); } to { transform: translate3d(4%, 3%, 0) scale(1.12); } }
</style>
</head>
<body><main><h1>Welcome to Makers Lab</h1><div class="underline"></div></main></body>
</html>
'@

function Get-ChromePath {
    $candidates = @(
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LocalAppData\Google\Chrome\Application\chrome.exe"
    )
    $path = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    if (-not $path) { throw 'Google Chrome was not found in the standard Windows install locations.' }
    return $path
}

function Get-DevToolsJson([string]$Path) {
    return Invoke-RestMethod -Uri "http://127.0.0.1:$DevToolsPort$Path" -TimeoutSec 2
}

function Receive-CdpMessage($Socket, [int]$TimeoutMs = 15000) {
    $timeout = New-Object Threading.CancellationTokenSource
    $timeout.CancelAfter($TimeoutMs)
    $buffer = New-Object byte[] 65536
    $stream = New-Object System.IO.MemoryStream
    do {
        $result = $Socket.ReceiveAsync((New-Object System.ArraySegment[byte] -ArgumentList @(,$buffer)), $timeout.Token).GetAwaiter().GetResult()
        if ($result.Count -gt 0) { $stream.Write($buffer, 0, $result.Count) }
    } while (-not $result.EndOfMessage)
    return [Text.Encoding]::UTF8.GetString($stream.ToArray()) | ConvertFrom-Json
}

function Send-CdpCommand($Socket, [int]$Id, [string]$Method, $Params = @{}) {
    Write-Host "CDP send: $Method (id $Id)"
    $payload = @{ id = $Id; method = $Method; params = $Params } | ConvertTo-Json -Compress -Depth 10
    $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
    $segment = New-Object System.ArraySegment[byte] -ArgumentList @(,$bytes)
    $Socket.SendAsync($segment, [Net.WebSockets.WebSocketMessageType]::Text, $true, [Threading.CancellationToken]::None).GetAwaiter().GetResult() | Out-Null
}

$sourceUrl = $null
$navigationUrl = $null
if (($Sample.IsPresent + [bool]$HtmlPath + [bool]$FilePath + [bool]$Url) -gt 1) {
    throw 'Choose exactly one source: -Sample, -HtmlPath, -FilePath, or -Url.'
}
if ($HtmlPath) {
    if (-not (Test-Path -LiteralPath $HtmlPath -PathType Leaf)) { throw "HTML file not found: $HtmlPath" }
    $html = Get-Content -Raw -LiteralPath $HtmlPath
    $sourceUrl = 'data:text/html;charset=utf-8,' + [Uri]::EscapeDataString($html)
} elseif ($Sample) {
    $defaultImage = Join-Path $PSScriptRoot '..\voice_agent\skills\cast_projector\default_cast.png'
    if (-not (Test-Path -LiteralPath $defaultImage -PathType Leaf)) { throw "Default projector image not found: $defaultImage" }
    $sourceUrl = ([Uri](Resolve-Path -LiteralPath $defaultImage).Path).AbsoluteUri
} elseif ($FilePath) {
    $resolvedPath = (Resolve-Path -LiteralPath $FilePath -ErrorAction Stop).Path
    if (-not (Test-Path -LiteralPath $resolvedPath -PathType Leaf)) { throw "File not found: $FilePath" }
    $sourceUrl = ([Uri]$resolvedPath).AbsoluteUri
} elseif ($Url) {
    if ($Url -notmatch '^https?://') {
        throw 'Chrome Cast URL sources must use http:// or https://. RTSP is not supported directly by Chrome tabs.'
    }
    $sourceUrl = 'data:text/html;charset=utf-8,' + [Uri]::EscapeDataString($sampleHtml)
    $navigationUrl = $Url
} else {
    $defaultImage = Join-Path $PSScriptRoot '..\voice_agent\skills\cast_projector\default_cast.png'
    if (-not (Test-Path -LiteralPath $defaultImage -PathType Leaf)) { throw "Default projector image not found: $defaultImage" }
    $sourceUrl = ([Uri](Resolve-Path -LiteralPath $defaultImage).Path).AbsoluteUri
}

$chrome = Get-ChromePath
$profile = Join-Path $env:TEMP "makers-lab-cast-$PID"
$chromeProcess = $null
$socket = $null
$castSinkName = $SinkName

try {
    $chromeProcess = Start-Process -FilePath $chrome -ArgumentList @(
        "--remote-debugging-port=$DevToolsPort", "--user-data-dir=$profile",
        '--new-window', '--kiosk', '--no-first-run', '--no-default-browser-check', $sourceUrl
    ) -PassThru

    if ($DevToolsPort -eq 0) {
        $portFile = Join-Path $profile 'DevToolsActivePort'
        for ($i = 0; $i -lt 40 -and -not (Test-Path -LiteralPath $portFile); $i++) {
            Start-Sleep -Milliseconds 250
        }
        if (-not (Test-Path -LiteralPath $portFile)) { throw 'Dedicated Chrome debugging port did not become available.' }
        $DevToolsPort = [int](Get-Content -LiteralPath $portFile -TotalCount 1)
    }

    $version = $null
    for ($i = 0; $i -lt 30 -and -not $version; $i++) {
        try { $version = Get-DevToolsJson '/json/version' } catch { Start-Sleep -Milliseconds 250 }
    }
    if (-not $version) { throw "Chrome DevTools did not become available on port $DevToolsPort." }

    $target = $null
    for ($i = 0; $i -lt 30 -and -not $target; $i++) {
        $targets = Get-DevToolsJson '/json/list'
        $target = $targets | Where-Object { $_.type -eq 'page' -and $_.webSocketDebuggerUrl } | Select-Object -First 1
        if (-not $target) { Start-Sleep -Milliseconds 250 }
    }
    if (-not $target) { throw 'Could not find the dedicated Chrome tab.' }

    $socket = New-Object Net.WebSockets.ClientWebSocket
    $socket.ConnectAsync([Uri]$target.webSocketDebuggerUrl, [Threading.CancellationToken]::None).GetAwaiter().GetResult() | Out-Null
    $nextId = 1
    Send-CdpCommand $socket $nextId 'Cast.enable'
    $enableId = $nextId; $nextId++
    $sinks = @()
    $deadline = [DateTime]::UtcNow.AddSeconds($DiscoverySeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        $remainingMs = [int][Math]::Max(100, ($deadline - [DateTime]::UtcNow).TotalMilliseconds)
        try { $message = Receive-CdpMessage $socket $remainingMs } catch { break }
        Write-Host ('CDP discovery: ' + ($message | ConvertTo-Json -Compress -Depth 6))
        if ($message.method -eq 'Cast.sinksUpdated') {
            $sinks = @($message.params.sinks)
            if ($sinks | Where-Object { $_.name -like "*$SinkName*" }) { break }
        }
        if ($message.id -eq $enableId -and $message.error) { throw ($message.error.message) }
    }
    $sink = $sinks | Where-Object { $_.name -eq $SinkName } | Select-Object -First 1
    if (-not $sink) { $sink = $sinks | Where-Object { $_.name -like "*$SinkName*" } | Select-Object -First 1 }
    if (-not $sink) {
        $available = ($sinks | ForEach-Object { $_.name }) -join ', '
        if (-not $available) {
            throw "No Google Cast receivers were discovered. Check that '$SinkName' is powered on, Cast is enabled, and the laptop and projector are on the same network without client isolation."
        }
        throw "Cast receiver '$SinkName' was not found. Discovered: $available"
    }
    $castSinkName = $sink.name

    if ($navigationUrl) {
        Send-CdpCommand $socket $nextId 'Page.navigate' @{ url = $navigationUrl }
        $navigateId = $nextId; $nextId++
        while ($true) {
            $message = Receive-CdpMessage $socket
            if ($message.id -eq $navigateId) {
                if ($message.error) { throw ($message.error.message) }
                if ($message.result.errorText) { throw ($message.result.errorText) }
                break
            }
        }
        $navigated = $false
        for ($i = 0; $i -lt 20 -and -not $navigated; $i++) {
            $targets = Get-DevToolsJson '/json/list'
            $navigated = [bool]($targets | Where-Object {
                $_.id -eq $target.id -and $_.url.TrimEnd('/') -eq $navigationUrl.TrimEnd('/')
            })
            if (-not $navigated) { Start-Sleep -Milliseconds 250 }
        }
        if (-not $navigated) {
            $seenUrls = ($targets | Where-Object { $_.type -eq 'page' } | ForEach-Object { $_.url }) -join ', '
            throw "Chrome did not navigate the cast tab to $navigationUrl. Tabs: $seenUrls"
        }
    }
    Send-CdpCommand $socket $nextId 'Cast.startTabMirroring' @{ sinkName = $sink.name }
    $startId = $nextId; $nextId++
    $startAccepted = $false
    $sessionActive = $false
    $sessionDeadline = [DateTime]::UtcNow.AddSeconds(20)
    while ([DateTime]::UtcNow -lt $sessionDeadline -and -not ($startAccepted -and $sessionActive)) {
        $remainingMs = [int][Math]::Max(100, ($sessionDeadline - [DateTime]::UtcNow).TotalMilliseconds)
        try { $message = Receive-CdpMessage $socket $remainingMs } catch { break }
        Write-Host ('CDP cast status: ' + ($message | ConvertTo-Json -Compress -Depth 6))
        if ($message.id -eq $startId) {
            if ($message.error) { throw ($message.error.message) }
            $startAccepted = $true
        }
        if ($message.method -eq 'Cast.issueUpdated' -and $message.params.issueMessage) {
            throw "Chrome Cast reported: $($message.params.issueMessage)"
        }
        if ($message.method -eq 'Cast.sinksUpdated') {
            $activeSink = $message.params.sinks | Where-Object { $_.name -eq $sink.name } | Select-Object -First 1
            if ($activeSink -and $activeSink.session) { $sessionActive = $true }
        }
    }
    if (-not $startAccepted -or -not $sessionActive) {
        throw "Chrome did not establish a Cast session on '$($sink.name)'."
    }
    Write-Output "CAST_READY Casting '$($target.title)' to '$($sink.name)'. Press Enter to stop."
    [Console]::ReadLine() | Out-Null
}
catch {
    Write-Output ('CAST_ERROR ' + $_.Exception.Message)
}
finally {
    if ($socket -and $socket.State -eq [Net.WebSockets.WebSocketState]::Open) {
        try { Send-CdpCommand $socket $nextId 'Cast.stopCasting' @{ sinkName = $castSinkName } } catch {}
        try { $socket.CloseAsync([Net.WebSockets.WebSocketCloseStatus]::NormalClosure, 'done', [Threading.CancellationToken]::None).GetAwaiter().GetResult() } catch {}
    }
    if ($chromeProcess -and -not $chromeProcess.HasExited) { Stop-Process -Id $chromeProcess.Id -Force }
    if (Test-Path -LiteralPath $profile) { Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction SilentlyContinue }
}
