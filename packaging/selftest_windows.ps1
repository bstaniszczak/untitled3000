<#
.SYNOPSIS
  Self-test the Windows portable zip: unpack it and run the app's --self-test twice.

.DESCRIPTION
      powershell -ExecutionPolicy Bypass -File packaging\selftest_windows.ps1 `
          -Zip dist\untitled3000-0.1.0-win-x64-portable.zip

  Unpacks the zip into a temporary folder (nothing is installed, the registry is not
  touched) and runs the unpacked untitled3000.exe --self-test with a temporary U3K_HOME:
  once with the current PATH, once with a PATH of System32 only, where the language
  servers, the Python for basedpyright and git must come from the bundled tools. Prints the
  Edge WebView2 runtime version first (the documentation and preview checks need it).
  Exit code 0 = passed. The release workflow runs it after build_windows.ps1; the installer
  itself is covered by smoke_windows.ps1.

.PARAMETER Zip
  The portable zip made by build_windows.ps1.

.PARAMETER TimeoutSeconds
  Upper bound for one self-test run (it is killed and counted as failed after that).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Zip,
    [int]$TimeoutSeconds = 300
)

$ErrorActionPreference = "Stop"
$WebView2Client = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

$failures = New-Object System.Collections.Generic.List[string]
function Check([bool]$Condition, [string]$What) {
    if ($Condition) { Write-Host "  ok    $What" -ForegroundColor Green }
    else { Write-Host "  FAIL  $What" -ForegroundColor Red; $failures.Add($What) }
}

function Get-WebView2Version {
    $keys = @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$WebView2Client",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$WebView2Client",
        "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$WebView2Client"
    )
    foreach ($key in $keys) {
        if (Test-Path $key) {
            $pv = (Get-ItemProperty $key -ErrorAction SilentlyContinue).pv
            if ($pv -and $pv -ne "0.0.0.0") { return $pv }
        }
    }
    return $null
}

# The app's redirected output: UTF-8 if it decodes as such, else the ANSI code page
# (Python's default for a redirected stdout on Windows).
function Read-Output([string]$Path) {
    if (-not (Test-Path $Path)) { return "" }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    try {
        return (New-Object System.Text.UTF8Encoding($false, $true)).GetString($bytes)
    } catch {
        try {
            $ansi = [System.Globalization.CultureInfo]::CurrentCulture.TextInfo.ANSICodePage
            return [System.Text.Encoding]::GetEncoding($ansi).GetString($bytes)
        } catch {
            return [System.Text.Encoding]::UTF8.GetString($bytes)
        }
    }
}

# Runs the exe with a temporary U3K_HOME (and optionally another PATH); returns
# @(exit code, output). A run that does not end in time is killed (exit code -999).
function Invoke-SelfTest([string]$Exe, [string]$PathValue) {
    $id = [guid]::NewGuid().ToString("N").Substring(0, 8)
    $home3k = Join-Path $Work "home-$id"
    $outFile = Join-Path $Work "out-$id.txt"
    $errFile = Join-Path $Work "err-$id.txt"
    New-Item -ItemType Directory -Force $home3k | Out-Null
    $savedHome = $env:U3K_HOME
    $savedPath = $env:PATH
    try {
        $env:U3K_HOME = $home3k
        if ($PathValue) { $env:PATH = $PathValue }
        $p = Start-Process -FilePath $Exe -ArgumentList @("--self-test") -PassThru -NoNewWindow `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    } finally {
        $env:U3K_HOME = $savedHome
        $env:PATH = $savedPath
    }
    $null = $p.Handle  # keeps the exit code readable after the process has ended
    if (-not $p.WaitForExit($TimeoutSeconds * 1000)) {
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        $code = -999
    } else {
        $p.WaitForExit()
        $code = $p.ExitCode
    }
    $out = Read-Output $outFile
    $err = Read-Output $errFile
    if ($err.Trim()) {
        Write-Host "        (stderr)"
        $err.Trim().Split("`n") | ForEach-Object { Write-Host "        $($_.TrimEnd())" }
    }
    $out.Trim().Split("`n") | ForEach-Object { Write-Host "        $($_.TrimEnd())" }
    return @($code, $out)
}

$Zip = (Resolve-Path $Zip).Path
$Work = Join-Path ([System.IO.Path]::GetTempPath()) ("u3k-zip-selftest-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Force $Work | Out-Null
Write-Host "work dir $Work"

try {
    $wv2 = Get-WebView2Version
    if ($wv2) { Write-Host "Edge WebView2 runtime $wv2" }
    else { Write-Host "Edge WebView2 runtime: not found in the registry" -ForegroundColor Yellow }

    Write-Host "`n== unpack $Zip"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($Zip, (Join-Path $Work "app"))
    $exe = Join-Path $Work "app\Untitled 3000\untitled3000.exe"
    Check (Test-Path $exe) "the zip holds 'Untitled 3000\untitled3000.exe'"

    if (Test-Path $exe) {
        Write-Host "`n== --self-test"
        $r = Invoke-SelfTest $exe ""
        Check ($r[0] -eq 0 -and $r[1] -match "SELFTEST RESULT ok") "self-test (exit code $($r[0]))"
        Check ($r[1] -match "SELFTEST docs ok") "documentation tab (WebView2)"
        Check ($r[1] -match "SELFTEST preview ok") "Markdown preview (WebView2)"
        Check ($r[1] -match "SELFTEST lsp_venv ok") "language server from a project's own uv .venv (needs uv on PATH)"

        Write-Host "`n== --self-test with PATH = System32 only (everything from the bundle)"
        $minimal = "$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\Wbem"
        $r = Invoke-SelfTest $exe $minimal
        Check ($r[0] -eq 0 -and $r[1] -match "SELFTEST RESULT ok") "self-test with no tools on PATH (exit code $($r[0]))"
        Check ($r[1] -match "SELFTEST bundled ok") "bundled ruff, Node.js, Python, ripgrep, uv, MinGit run"
        Check ($r[1] -match "SELFTEST lsp ok .*basedpyright running \(bundled\).*ruff running \(bundled\)") "bundled basedpyright + ruff: running, diagnostics, hover"
        Check ($r[1] -match "SELFTEST git ok .*\(git: bundled\)") "git gutter with the bundled MinGit"
    }
} finally {
    Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
}

Write-Host ""
if ($failures.Count -gt 0) {
    Write-Host "SELF-TEST FAILED ($($failures.Count)):" -ForegroundColor Red
    $failures | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    exit 1
}
Write-Host "SELF-TEST PASSED" -ForegroundColor Green
