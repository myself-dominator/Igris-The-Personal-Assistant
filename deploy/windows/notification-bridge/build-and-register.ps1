#Requires -Version 5.1
<#
Builds the minimal Windows UserNotificationListener sender-only bridge executable
and optionally packs a sparse MSIX package for external-location registration.
Never changes Windows privacy settings or enables Developer Mode automatically.
#>
param(
    [string]$OutDir = (Join-Path $PSScriptRoot "out"),
    [switch]$PackMsix,
    [switch]$RegisterSparse
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null

$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) {
    throw "csc.exe not found at $csc"
}

$winmd = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\UnionMetadata" -Filter "Windows.winmd" -Recurse |
    Where-Object { $_.FullName -notlike "*\Facade\*" } |
    Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
if (-not $winmd) {
    throw "Windows.winmd not found under Windows Kits\10\UnionMetadata"
}

$runtimeAsm = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\System.Runtime.WindowsRuntime.dll"
$netStd = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\netstandard.dll"

$win32Manifest = Join-Path $PSScriptRoot "IgrisNotificationBridge.exe.manifest"
if (-not (Test-Path -LiteralPath $win32Manifest -PathType Leaf)) {
    throw "Win32 application manifest not found at $win32Manifest"
}

$exePath = Join-Path $OutDir "IgrisNotificationBridge.exe"
$refs = @(
    "/r:$winmd",
    "/r:$runtimeAsm",
    "/r:System.Web.Extensions.dll",
    "/r:System.Runtime.dll"
)
if (Test-Path $netStd) { $refs += "/r:$netStd" }

& $csc /nologo /target:exe "/out:$exePath" "/win32manifest:$win32Manifest" @refs (Join-Path $PSScriptRoot "IgrisNotificationBridge.cs")
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}
Write-Host "Built: $exePath"

if ($PackMsix) {
    $makeappx = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Filter "makeappx.exe" -Recurse |
        Where-Object { $_.FullName -like "*\x64\*" } |
        Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
    if (-not $makeappx) { throw "makeappx.exe not found" }

    $stage = Join-Path $OutDir "pkg"
    $stageAssets = Join-Path $stage "Assets"
    New-Item -ItemType Directory -Path $stageAssets -Force | Out-Null
    Copy-Item (Join-Path $PSScriptRoot "AppxManifest.xml") (Join-Path $stage "AppxManifest.xml") -Force
    $srcAssets = Join-Path $PSScriptRoot "Assets"
    if (Test-Path $srcAssets) {
        Copy-Item (Join-Path $srcAssets "*.png") $stageAssets -Force
    }
    $msixPath = Join-Path $OutDir "IgrisNotificationBridge.msix"
    & $makeappx pack /d $stage /p $msixPath /nv /o
    if ($LASTEXITCODE -ne 0) {
        throw "makeappx.exe failed with exit code $LASTEXITCODE"
    }
    Write-Host "Packed sparse package (unsigned): $msixPath"
}

if ($RegisterSparse) {
    $manifestPath = Join-Path $PSScriptRoot "AppxManifest.xml"
    Write-Host "Registering requires Windows Developer Mode or a user-trusted signature on the MSIX."
    Add-AppxPackage -Register $manifestPath -ExternalLocation $OutDir
}
