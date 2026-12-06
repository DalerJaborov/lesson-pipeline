# Usage:  .\lesson.ps1 "https://link1" ["https://link2" ...] [-Model turbo|small|medium|large] [-NoFrames]
param([Parameter(Mandatory, ValueFromRemainingArguments)][string[]]$Url, [string]$Model = "turbo", [switch]$NoFrames)
$ErrorActionPreference = "Stop"
$Repo = "jabarovdaler/lesson-pipeline"
$Root = "D:\AI-Tools\lesson-tool"
$Pass = (Get-Content "$Root\.passphrase" -Raw).Trim()
$Links = ($Url | Where-Object { $_ -notmatch '^-' }) -join "`n"
$frames = if ($NoFrames) { "false" } else { "true" }
$before = gh run list -R $Repo --workflow lesson.yml --limit 1 --json databaseId --jq '.[0].databaseId' 2>$null
gh workflow run lesson.yml -R $Repo -f "url=$Links" -f "model=$Model" -f "frames=$frames"
$id = $before
for ($i = 0; $i -lt 30 -and $id -eq $before; $i++) { Start-Sleep 3; $id = gh run list -R $Repo --workflow lesson.yml --limit 1 --json databaseId --jq '.[0].databaseId' }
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
