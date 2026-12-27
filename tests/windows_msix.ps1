# Test an isolated MSIX with the Windows SDK on the disposable Windows runner.
# The test identity is reserved for unsigned test packages. Never distribute it.
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'This installation test requires a disposable GitHub-hosted Windows runner.'
}

$name = 'TokenLens.Test'
$aliases = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
if ((Get-AppxPackage -Name $name) -or (Test-Path -LiteralPath "$aliases\tokenlens-cli.exe")) {
    throw 'A test package or CLI alias already exists. Use a clean runner.'
}

$file = Join-Path $env:RUNNER_TEMP 'TokenLens.Test.msix'
python install/windows/msix.py --app dist/TokenLens --output $file --test-package
if ($LASTEXITCODE) { throw 'MakeAppx failed to build the test package.' }

try {
    Add-AppxPackage -Path $file -AllowUnsigned
    $package = Get-AppxPackage -Name $name
    if (!$package -or $package.Architecture -ne 'X64' -or $package.Status -ne 'Ok') {
        throw 'Windows did not register a healthy x64 test package.'
    }
    Write-Host "Testing $($package.PackageFullName)"
    python tests/windows_bundle.py $aliases --package-full-name $package.PackageFullName
    if ($LASTEXITCODE) { throw 'Packaged application checks failed.' }
} finally {
    Get-AppxPackage -Name $name | Remove-AppxPackage
}
if (Get-AppxPackage -Name $name) { throw 'Windows did not remove the test package.' }
