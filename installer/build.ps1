# Run from PowerShell on Windows x64. The installed app needs no build tools.
[CmdletBinding()]
param([string]$DesktopExe, [string]$Python, [switch]$Lab)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$release = Join-Path $root 'output\installer'
$target = Join-Path $root 'output\build\cargo'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$work = Join-Path $root ('output\build\setup-' + [Guid]::NewGuid().ToString('N'))
New-Item -Path $work,$release -ItemType Directory -Force | Out-Null
$oldPath=$env:PATH
if (!(Get-Command ffmpeg.exe -ErrorAction SilentlyContinue)) {
    foreach ($bin in @((Join-Path $root 'ffmpeg\bin'),'C:\ffmpeg\bin')) {
        if (Test-Path (Join-Path $bin 'ffmpeg.exe')) { $env:PATH="$bin;$env:PATH";break }
    }
}
$oldTarget=$env:CARGO_TARGET_DIR
$oldFlags=$env:CARGO_ENCODED_RUSTFLAGS
function Invoke-CheckedBuild([string]$program, [string[]]$parameters) {
    & $program @parameters
    if ($LASTEXITCODE -ne 0) {throw "$program returned $LASTEXITCODE"}
}
Push-Location $root
try {
    if (!$DesktopExe) {
        $env:CARGO_TARGET_DIR=$target
        $env:CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$env:USERPROFILE=builder"+[char]31+"--remap-path-prefix=$root=OptiCue"
        Push-Location desktop
        try {
            Invoke-CheckedBuild 'npm.cmd' @('ci')
            Invoke-CheckedBuild 'npm.cmd' @('run','tauri','--','build','--no-bundle','--','--locked')
        } finally { Pop-Location }
        $DesktopExe=Join-Path $target 'release\opticue-desktop.exe'
    }
    if (!$Python) { $Python = if (Test-Path .venv\Scripts\python.exe) {'.venv\Scripts\python.exe'} else {'python.exe'} }
    Invoke-CheckedBuild $Python @('-I','-B','installer\package.py',$DesktopExe,$work)
    $zip=Join-Path $work 'payload.zip'
    $destination=Join-Path $release 'OptiCue-Setup.exe'
    $options=@('/nologo','/optimize+','/platform:x64','/target:winexe','/win32manifest:installer\setup.manifest',
        '/win32icon:desktop\src-tauri\icons\icon.ico','/r:System.IO.Compression.dll','/r:System.IO.Compression.FileSystem.dll',
        "/resource:$zip,Payload", 'installer\Setup.cs','installer\Install.cs')
    if ($Lab) {
        $destination=Join-Path $root 'output\build\OptiCue-Lab.exe'
        $options=@('/target:exe','/define:QA')+@($options | Where-Object {$_ -ne '/target:winexe'})+@('installer\Lab.cs')
    }
    Invoke-CheckedBuild $compiler (@("/out:$destination")+$options)
    $hash=(Get-FileHash -Algorithm SHA256 -LiteralPath $destination).Hash.ToLowerInvariant()
    "$hash  $(Split-Path -Leaf $destination)" | Set-Content -Encoding ascii -LiteralPath "$destination.sha256"
    Write-Output "Built $destination"
    Write-Output "$hash  $((Get-Item -LiteralPath $destination).Length) bytes"
} finally {
    $env:PATH=$oldPath
    $env:CARGO_TARGET_DIR=$oldTarget
    $env:CARGO_ENCODED_RUSTFLAGS=$oldFlags
    Pop-Location
    if ((Resolve-Path -LiteralPath $work).Path -eq $work -and (Split-Path -Parent $work) -eq (Join-Path $root 'output\build') -and (Split-Path -Leaf $work) -match '^setup-[a-f0-9]{32}$') {
        Remove-Item -LiteralPath $work -Force -Recurse
    }
}
