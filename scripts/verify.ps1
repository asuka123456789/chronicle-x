$ErrorActionPreference = "Stop"

function Invoke-Checked {
  param([Parameter(Mandatory = $true)][scriptblock]$Command)
  & $Command
  if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
  }
}

function Invoke-ExpectedFailure {
  param(
    [Parameter(Mandatory = $true)][scriptblock]$Command,
    [Parameter(Mandatory = $true)][string]$ExpectedMessage
  )

  $previousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    $output = & $Command 2>&1
    $exitCode = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }

  if ($exitCode -eq 0) {
    $output | ForEach-Object { Write-Warning $_ }
    throw "Expected command to fail, but it exited successfully."
  }

  $outputText = $output -join [Environment]::NewLine
  if (-not $outputText.Contains($ExpectedMessage)) {
    $output | ForEach-Object { Write-Warning $_ }
    throw "Expected failing command output to contain '$ExpectedMessage'."
  }
}

function Test-PythonModule {
  param([Parameter(Mandatory = $true)][string]$Name)
  python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$Name') else 1)"
  return $LASTEXITCODE -eq 0
}

function Resolve-FreeTcpPort {
  param(
    [int]$StartPort = 8031,
    [int]$EndPort = 8099
  )

  foreach ($port in $StartPort..$EndPort) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Parse("127.0.0.1"), $port)
    try {
      $listener.Start()
      return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    }
    catch {
      continue
    }
    finally {
      $listener.Stop()
    }
  }
  throw "Unable to find a free loopback TCP port in range $StartPort-$EndPort."
}

function Remove-TempPathIfSafe {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  $resolvedPath = [System.IO.Path]::GetFullPath($PathValue)
  $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
  if (
    $resolvedPath.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
    (Test-Path -LiteralPath $resolvedPath)
  ) {
    Remove-Item -LiteralPath $resolvedPath -Recurse -Force
  }
}

function Update-ReleaseManifestKeyArtifact {
  param(
    [Parameter(Mandatory = $true)]$Manifest,
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][string]$RelativePath
  )

  $artifact = $Manifest.key_artifacts |
    Where-Object { $_.path -eq $RelativePath } |
    Select-Object -First 1
  if ($null -eq $artifact) {
    throw "Test fixture release manifest is missing key artifact: $RelativePath"
  }

  $artifactPath = Join-Path $PackagePath $RelativePath
  $oldBytes = [int64]$artifact.bytes
  $artifactFile = Get-Item -LiteralPath $artifactPath
  $artifact.bytes = [int64]$artifactFile.Length
  $artifact.sha256 = (Get-FileHash -LiteralPath $artifactPath -Algorithm SHA256).Hash.ToLowerInvariant()
  $Manifest.total_bytes = [int64]$Manifest.total_bytes + ([int64]$artifactFile.Length - $oldBytes)
}

function Assert-DesktopPreviewStartupDiagnostics {
  param([Parameter(Mandatory = $true)][string]$DataRoot)

  $resolvedDataRoot = [System.IO.Path]::GetFullPath($DataRoot)
  $diagnosticPath = Join-Path $resolvedDataRoot "desktop-preview-startup.json"
  if (-not (Test-Path -LiteralPath $diagnosticPath)) {
    throw "Desktop preview startup diagnostics are missing: $diagnosticPath"
  }

  $diagnostics = Get-Content -LiteralPath $diagnosticPath -Raw | ConvertFrom-Json
  if ($diagnostics.schema -ne "chroniclex.desktop-preview-startup.v1") {
    throw "Desktop preview startup diagnostics schema is unexpected: $($diagnostics.schema)"
  }
  if ($diagnostics.status -notin @("api_healthy", "existing_api_healthy")) {
    throw "Desktop preview startup diagnostics status is unexpected after smoke: $($diagnostics.status)"
  }
  if ($diagnostics.data_root -ne $resolvedDataRoot) {
    throw "Desktop preview startup diagnostics data_root is unexpected: $($diagnostics.data_root)"
  }
  if ([int]$diagnostics.api_port -lt 1 -or [int]$diagnostics.api_port -gt 65535) {
    throw "Desktop preview startup diagnostics api_port is outside the valid range: $($diagnostics.api_port)"
  }
  if ($diagnostics.smoke_test -ne $true) {
    throw "Desktop preview startup diagnostics smoke_test should be true for verifier smoke."
  }
  foreach ($field in @("api_origin", "database_path", "python_path", "backend_command", "backend_stdout_log", "backend_stderr_log")) {
    if ($null -eq $diagnostics.$field -or [string]::IsNullOrWhiteSpace([string]$diagnostics.$field)) {
      throw "Desktop preview startup diagnostics missing required field: $field"
    }
  }
}

function Assert-DesktopPreviewStartupFailureDiagnostics {
  param(
    [Parameter(Mandatory = $true)][string]$DataRoot,
    [Parameter(Mandatory = $true)][int]$ExpectedPort
  )

  $resolvedDataRoot = [System.IO.Path]::GetFullPath($DataRoot)
  $diagnosticPath = Join-Path $resolvedDataRoot "desktop-preview-startup.json"
  if (-not (Test-Path -LiteralPath $diagnosticPath)) {
    throw "Desktop preview startup failure diagnostics are missing: $diagnosticPath"
  }

  $diagnostics = Get-Content -LiteralPath $diagnosticPath -Raw | ConvertFrom-Json
  if ($diagnostics.schema -ne "chroniclex.desktop-preview-startup.v1") {
    throw "Desktop preview startup failure diagnostics schema is unexpected: $($diagnostics.schema)"
  }
  if ($diagnostics.status -ne "api_startup_failed") {
    throw "Desktop preview startup failure diagnostics status is unexpected: $($diagnostics.status)"
  }
  if ($diagnostics.data_root -ne $resolvedDataRoot) {
    throw "Desktop preview startup failure diagnostics data_root is unexpected: $($diagnostics.data_root)"
  }
  if ([int]$diagnostics.api_port -ne $ExpectedPort) {
    throw "Desktop preview startup failure diagnostics api_port is unexpected: $($diagnostics.api_port)"
  }
  if ($diagnostics.smoke_test -ne $true) {
    throw "Desktop preview startup failure diagnostics smoke_test should be true for verifier smoke."
  }
  if ([string]::IsNullOrWhiteSpace([string]$diagnostics.error_message)) {
    throw "Desktop preview startup failure diagnostics should preserve the startup error message."
  }
  foreach ($field in @("api_origin", "database_path", "python_path", "backend_command", "backend_stdout_log", "backend_stderr_log")) {
    if ($null -eq $diagnostics.$field -or [string]::IsNullOrWhiteSpace([string]$diagnostics.$field)) {
      throw "Desktop preview startup failure diagnostics missing required field: $field"
    }
  }
}

Invoke-Checked { python -m pytest }

Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-desktop-preview.ps1 -DryRun }
Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\package-desktop-preview.ps1 -DryRun }
Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke-package-preview.ps1 -DryRun }

$missingPackageReleaseRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-missing-package-smoke-$([guid]::NewGuid())"
$missingPackageDataRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-missing-package-data-$([guid]::NewGuid())"
try {
  Invoke-ExpectedFailure `
    -ExpectedMessage "Cannot verify existing packaged preview because package path is missing" `
    -Command {
      powershell `
        -NoProfile `
        -ExecutionPolicy Bypass `
        -File .\scripts\smoke-package-preview.ps1 `
        -SkipPackageBuild `
        -ReleaseRoot $missingPackageReleaseRoot `
        -PackageName MissingChronicleXPackage `
        -DataRoot $missingPackageDataRoot
    }
}
finally {
  foreach ($pathToClean in @($missingPackageReleaseRoot, $missingPackageDataRoot)) {
    $resolvedPath = [System.IO.Path]::GetFullPath($pathToClean)
    $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
    if (
      $resolvedPath.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
      (Test-Path -LiteralPath $resolvedPath)
    ) {
      Remove-Item -LiteralPath $resolvedPath -Recurse -Force
    }
  }
}

$desktopPreviewSmokeRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-desktop-preview-smoke-$([guid]::NewGuid())"
try {
  Invoke-Checked {
    powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\start-desktop-preview.ps1 `
      -SmokeTest `
      -ApiPort 0 `
      -DataRoot $desktopPreviewSmokeRoot `
      -ApiStartupTimeoutSeconds 45
  }
  Assert-DesktopPreviewStartupDiagnostics -DataRoot $desktopPreviewSmokeRoot
}
finally {
  $resolvedSmokeRoot = [System.IO.Path]::GetFullPath($desktopPreviewSmokeRoot)
  $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
  if (
    $resolvedSmokeRoot.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
    (Test-Path -LiteralPath $resolvedSmokeRoot)
  ) {
    Remove-Item -LiteralPath $resolvedSmokeRoot -Recurse -Force
  }
}

$desktopPreviewFailureRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-desktop-preview-failure-smoke-$([guid]::NewGuid())"
$blockedPortListener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Parse("127.0.0.1"), 0)
try {
  $blockedPortListener.Start()
  $blockedPort = ([System.Net.IPEndPoint]$blockedPortListener.LocalEndpoint).Port
  $previousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    $failureOutput = powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\start-desktop-preview.ps1 `
      -SmokeTest `
      -ApiPort $blockedPort `
      -DataRoot $desktopPreviewFailureRoot `
      -ApiStartupTimeoutSeconds 6 2>&1
    $failureExitCode = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }
  if ($failureExitCode -eq 0) {
    $failureOutput | ForEach-Object { Write-Warning $_ }
    throw "Desktop preview startup failure smoke unexpectedly succeeded on occupied port $blockedPort."
  }
  try {
    Assert-DesktopPreviewStartupFailureDiagnostics -DataRoot $desktopPreviewFailureRoot -ExpectedPort $blockedPort
  }
  catch {
    $failureOutput | ForEach-Object { Write-Warning $_ }
    throw
  }
}
finally {
  $blockedPortListener.Stop()
  Remove-TempPathIfSafe -PathValue $desktopPreviewFailureRoot
}

if (Test-PythonModule -Name "ruff") {
  Invoke-Checked { python -m ruff check backend/src backend/tests benchmarks }
}

if (Test-PythonModule -Name "mypy") {
  Invoke-Checked { python -m mypy backend/src }
}

if (Test-Path -LiteralPath "frontend/node_modules") {
  Push-Location frontend
  try {
    Invoke-Checked { npm run lint }
    Invoke-Checked { npm run typecheck }
    Invoke-Checked { npm run security:electron }
    Invoke-Checked { npm run build }
  }
  finally {
    Pop-Location
  }

  $packagedPreviewPort = Resolve-FreeTcpPort
  Invoke-Checked {
    powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\smoke-package-preview.ps1 `
      -SkipBuild `
      -ApiPort $packagedPreviewPort
  }

  $packageName = "ChronicleX-win32-x64-technical-preview"
  $manifestTamperReleaseRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-manifest-tamper-smoke-$([guid]::NewGuid())"
  $manifestTamperDataRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-manifest-tamper-data-$([guid]::NewGuid())"
  try {
    New-Item -ItemType Directory -Path $manifestTamperReleaseRoot | Out-Null
    Copy-Item -LiteralPath (Join-Path "release" $packageName) -Destination $manifestTamperReleaseRoot -Recurse -Force
    $releaseManifestPath = Join-Path $manifestTamperReleaseRoot "$packageName/RELEASE-MANIFEST.json"
    $releaseManifest = Get-Content -LiteralPath $releaseManifestPath -Raw | ConvertFrom-Json
    $releaseManifest.consumer_installer = $true
    $releaseManifest | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $releaseManifestPath -Encoding UTF8

    $manifestTamperPort = Resolve-FreeTcpPort
    Invoke-ExpectedFailure `
      -ExpectedMessage "Release manifest must not identify this package as a consumer installer." `
      -Command {
        powershell `
          -NoProfile `
          -ExecutionPolicy Bypass `
          -File .\scripts\smoke-package-preview.ps1 `
          -SkipPackageBuild `
          -ReleaseRoot $manifestTamperReleaseRoot `
          -PackageName $packageName `
          -DataRoot $manifestTamperDataRoot `
          -ApiPort $manifestTamperPort
      }
  }
  finally {
    foreach ($pathToClean in @($manifestTamperReleaseRoot, $manifestTamperDataRoot)) {
      Remove-TempPathIfSafe -PathValue $pathToClean
    }
  }

  $runtimeMismatchReleaseRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-runtime-mismatch-smoke-$([guid]::NewGuid())"
  $runtimeMismatchDataRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-runtime-mismatch-data-$([guid]::NewGuid())"
  try {
    New-Item -ItemType Directory -Path $runtimeMismatchReleaseRoot | Out-Null
    Copy-Item -LiteralPath (Join-Path "release" $packageName) -Destination $runtimeMismatchReleaseRoot -Recurse -Force
    $runtimeLayoutPath = Join-Path $runtimeMismatchReleaseRoot "$packageName/resources/backend/BACKEND-RUNTIME-LAYOUT.json"
    $runtimeLayout = Get-Content -LiteralPath $runtimeLayoutPath -Raw | ConvertFrom-Json
    $runtimeLayout.bundled_python = $true
    $runtimeLayout | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $runtimeLayoutPath -Encoding UTF8

    $releaseManifestPath = Join-Path $runtimeMismatchReleaseRoot "$packageName/RELEASE-MANIFEST.json"
    $releaseManifest = Get-Content -LiteralPath $releaseManifestPath -Raw | ConvertFrom-Json
    Update-ReleaseManifestKeyArtifact `
      -Manifest $releaseManifest `
      -PackagePath (Join-Path $runtimeMismatchReleaseRoot $packageName) `
      -RelativePath "resources/backend/BACKEND-RUNTIME-LAYOUT.json"
    $releaseManifest | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $releaseManifestPath -Encoding UTF8

    $runtimeMismatchPort = Resolve-FreeTcpPort
    Invoke-ExpectedFailure `
      -ExpectedMessage "Release manifest bundled_python (False) does not match backend runtime layout (True)" `
      -Command {
        powershell `
          -NoProfile `
          -ExecutionPolicy Bypass `
          -File .\scripts\smoke-package-preview.ps1 `
          -SkipPackageBuild `
          -ReleaseRoot $runtimeMismatchReleaseRoot `
          -PackageName $packageName `
          -DataRoot $runtimeMismatchDataRoot `
          -ApiPort $runtimeMismatchPort
      }
  }
  finally {
    foreach ($pathToClean in @($runtimeMismatchReleaseRoot, $runtimeMismatchDataRoot)) {
      Remove-TempPathIfSafe -PathValue $pathToClean
    }
  }
}
