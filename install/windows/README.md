# TokenLens for Windows

Use the x64 installer or portable ZIP on Windows 10 or 11. Both include the dashboard, notification area icon, CLI and their Python and GTK runtime. You can use them without administrator rights, WSL or a separate Python installation.

## Verify the packages

Download the [installer](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64-setup.exe) or [portable ZIP](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64.zip) and save [SHA256SUMS](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/SHA256SUMS) in the same folder. Both packages are unsigned. Windows may show an unknown publisher warning.

Before running setup or extracting the ZIP, open PowerShell in the download folder. Run the first command and the one for your package.

```powershell
Get-Content .\SHA256SUMS
Get-FileHash -Algorithm SHA256 .\TokenLens-1.1.0-windows-x64-setup.exe
Get-FileHash -Algorithm SHA256 .\TokenLens-1.1.0-windows-x64.zip
```

Compare the hash with the line for your file, ignoring letter case. If they differ, stop and download the files again from the [1.1.0 release](https://github.com/sauucee/TokenLens/releases/tag/v1.1.0). A matching hash checks file integrity. It cannot verify the publisher's identity.

## Install or unpack

- **Installer** — Run `TokenLens-1.1.0-windows-x64-setup.exe`. Setup installs to `%LOCALAPPDATA%\Programs\TokenLens` for the current user and adds **TokenLens** and **TokenLens Tray** to Start. Select **Start tray at sign-in** if you want background scans after signing in. This option starts off unchecked.
- **Portable ZIP** — Extract `TokenLens-1.1.0-windows-x64.zip` into a fresh folder. Open `TokenLens\TokenLens.exe`. Keep `runtime` and the other files beside the executables. The portable package uses the same per-user data folder as the installer.

Open **Data sources** (Ctrl+I) to review detected sources and the last scan. The dashboard checks for changes while open. For usage in the notification area, choose **Start system tray** in its menu. Click the icon to open the dashboard. Right-click for today's usage, the last seven or 30 days, individual agents and **Scan now**. Selecting a period or agent opens that view in the dashboard.

The tray scans on startup and every three minutes. Closing the dashboard leaves the tray running. Choose **Quit tray** to stop it. When both are closed, TokenLens schedules no further scans.

## PowerShell commands

For an installed copy, run `Set-Location "$env:LOCALAPPDATA\Programs\TokenLens"`. For a portable copy, open PowerShell in the extracted folder that contains `tokenlens-cli.exe`.

```powershell
.\tokenlens-cli.exe doctor
.\tokenlens-cli.exe scan
.\tokenlens-cli.exe status --json
.\tokenlens-cli.exe dashboard --days 7 --agent codex
.\tokenlens-cli.exe audit
```

If the dashboard fails to open, run `.\tokenlens-cli.exe dashboard` to see the error. If the runtime is missing, extract the complete ZIP again or rerun setup.

### Missing Codex usage

1. Check **Data sources** or `.\tokenlens-cli.exe doctor`. By default TokenLens looks in `%USERPROFILE%\.codex\sessions` and `%USERPROFILE%\.codex\archived_sessions`. A separate Windows account or WSL distribution can have a different home folder.
2. If your logs live elsewhere, close the dashboard and quit the tray. Set `CODEX_HOME` to the parent of `sessions` or `archived_sessions` and run the commands below from the same PowerShell window. Replace the sample folder with your own. An explicit `TOKENLENS_HOME` takes precedence over `CODEX_HOME`.
3. Check the date range and agent filter. Only local logs containing token counts can contribute usage. See [how TokenLens counts tokens](../../README.md#what-the-counts-mean).

```powershell
$env:CODEX_HOME = 'D:\Agent data\.codex'
.\tokenlens-cli.exe doctor
.\tokenlens-cli.exe scan --force
.\TokenLens.exe
```

This setting applies to programs launched from that PowerShell session. For Start menu launches, set `CODEX_HOME` in your Windows user environment and restart the app and tray after the change takes effect.

## Update or remove

Close the dashboard, choose **Quit tray** and let any scan finish. Run the new installer to upgrade. Setup remembers the existing sign-in shortcut. To update a portable copy, unpack the new version into a fresh folder.

To uninstall, open **Settings → Apps**, find **TokenLens** and choose **Uninstall**. For a portable copy, remove the unpacked folder. Both approaches keep `%LOCALAPPDATA%\TokenLens\tokenlens.db` and `%LOCALAPPDATA%\TokenLens\appearance`. The cache can contain history that is no longer available in the original logs.

For unattended installation, pass `/S` to setup. Add `/TRAYSTARTUP` to enable the sign-in shortcut. Silent setup returns exit code 32 when the app is in use. Close it and retry.

## Build on Linux

Use Python 3.14 or newer, `glib-compile-schemas`, NSIS (`makensis`) and the x64 MinGW-w64 cross-tools (`x86_64-w64-mingw32-gcc`, `x86_64-w64-mingw32-windres` and `x86_64-w64-mingw32-objdump`). On Ubuntu, install the build tools below and ensure `python3` points to a suitable Python interpreter. Run the build from the repository root.

```sh
sudo apt-get install gcc-mingw-w64-x86-64 binutils-mingw-w64-x86-64 nsis libglib2.0-bin
python3 --version
python3 install/windows/build.py --output dist
(cd dist && sha256sum --check SHA256SUMS)
```

The build writes the ZIP, setup program and checksum manifest to `dist`. Add `--packages /path/to/cache` to reuse a directory of downloaded runtime packages.

### Test on Windows

Use a clean, disposable Windows account with a separate Python installation. Copy the three build outputs into `dist` under the checkout and verify them as above. The installer test creates and removes a real per-user installation, Start menu entries, a startup shortcut and registry entries. It refuses to run if it finds an existing installation or data directory.

```powershell
python -m pip install --only-binary=:all: Pillow
python -m unittest discover -s tests -t .
python tests/windows_installer.py .\dist\TokenLens-1.1.0-windows-x64-setup.exe
Expand-Archive .\dist\TokenLens-1.1.0-windows-x64.zip -DestinationPath .\dist
python tests/windows_bundle.py .\dist\TokenLens
```

The bundle test uses synthetic Codex records and a temporary profile. It opens the packaged dashboard and tray, checks that repeat launches reuse the existing windows, and verifies incremental scans and totals.
