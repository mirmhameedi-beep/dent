param([string]$Prefix = "polish", [string]$Extra = "")
$e = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
$o = Split-Path -Parent $MyInvocation.MyCommand.Path
$views = @("three_quarter", "closeup", "front", "rear", "bottom")
foreach ($v in $views) {
  $prof = Join-Path $env:TEMP ("edge_shot_" + [guid]::NewGuid().ToString("N"))
  $url = "http://127.0.0.1:8080/?rock=2&view=$v&still=1$Extra"
  & $e --headless=new --disable-gpu-sandbox --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist --hide-scrollbars --window-size=1000,760 --virtual-time-budget=40000 --user-data-dir="$prof" --screenshot="$o\${Prefix}_$v.png" $url | Out-Null
  Write-Host "$v" (Test-Path "$o\${Prefix}_$v.png")
}
