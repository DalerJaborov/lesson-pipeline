# Usage:  .\lesson.ps1 "https://link1" ["https://link2" ...] [-Model turbo|small|medium|large] [-NoFrames]
param([Parameter(Mandatory, Position=0, ValueFromRemainingArguments)][string[]]$Url, [string]$Model = "turbo", [string]$Lang = "auto", [switch]$NoFrames)
$ErrorActionPreference = "Stop"
$Repo = "DalerJaborov/lesson-pipeline"
$Root = "D:\AI-Tools\lesson-tool"
$Pass = (Get-Content "$Root\.passphrase" -Raw).Trim()
$Links = ($Url | Where-Object { $_ -notmatch '^-' }) -join "`n"
$frames = if ($NoFrames) { "false" } else { "true" }
$out = gh workflow run lesson.yml -R $Repo -f "url=$Links" -f "model=$Model" -f "frames=$frames" -f "lang=$Lang" 2>&1 | Out-String
if ($out -match '/runs/(\d+)') { $id = $Matches[1] } else { throw "Could not start run: $out" }
Write-Host "Run $id started. Waiting..."
gh run watch $id -R $Repo --exit-status | Out-Null
$tmp = Join-Path $env:TEMP "lesson-$id"; New-Item -ItemType Directory -Force $tmp | Out-Null
gh run download $id -R $Repo -n result -D $tmp
$openssl = "C:\Program Files\Git\usr\bin\openssl.exe"
$env:LESSON_PASS = $Pass
& $openssl enc -d -aes-256-cbc -pbkdf2 -pass env:LESSON_PASS -in "$tmp\result.enc" -out "$tmp\result.tgz"
$dest = "$Root\out\$(Get-Date -Format yyyy-MM-dd_HH-mm)"; New-Item -ItemType Directory -Force $dest | Out-Null
tar -xzf "$tmp\result.tgz" -C $dest
Remove-Item $tmp -Recurse -Force; Remove-Item Env:LESSON_PASS
gh run delete $id -R $Repo   # no traces on GitHub
Write-Host "Done -> $dest"



