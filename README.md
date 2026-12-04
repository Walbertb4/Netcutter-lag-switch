# NetCutter

A lightweight Windows utility for instantly cutting or buffering network traffic for one or more selected applications using a global hotkey. Built to test connection-loss handling, packet bursts, and anti-lag-switch mechanics during game development while keeping voice chat and other background apps online.

## Features

- **Per-application targeting**: select one or more running processes (Task Manager style) or browse for any `.exe` manually, with live search filtering.
- **Two packet engines**:
  - **Standard Cut (`Packet Buffer: OFF`)** — blocks inbound & outbound packets for target `.exe`s in `<1ms` via a dynamic Windows Filtering Platform (WFP / `fwpuclnt.dll`) session.
  - **Packet Buffer (`Packet Buffer: ON`)** — intercepts packets belonging to the target `.exe`s' active TCP/UDP sockets via WinDivert (`pydivert`), holds them in a FIFO memory queue while active, and flushes/sends all queued packets at once on release.
- **Four trigger modes**:
  - **Hold** — active while the hotkey is held down, restored on release.
  - **Toggle** — each press flips between active and restored.
  - **Timed** — active for X seconds, then restored automatically.
  - **Cycle** — repeating On/Off loop in milliseconds until pressed again.
- **Global keyboard & mouse hotkeys**: bind any keyboard key or mouse button (`Right`, `Middle`, `Mouse 4`, `Mouse 5`) with persistent configuration in `%APPDATA%\NetCutter\config.json`.
- **Modern dark PySide6 UI & non-activating Overlay**: frameless dark interface with custom title bar plus an always-on-top draggable overlay (`WS_EX_NOACTIVATE`) showing live state, queued packet count, and elapsed time.

## Requirements

- Windows 10 or later (64-bit)
- Python 3.10+
- Administrator privileges (required for WFP, WinDivert, and global input hooks)

## Running from Source

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

## Building Standalone Executable

```bat
build.bat
```

Produces `dist\NetCutter.exe` with automatic UAC Administrator elevation.

## Scope and Intended Use

Designed for controlled testing of your own game or networked application's resilience to connection drops and delayed packet bursts. Not intended for use against third-party services or unauthorized systems.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.

## Special Thanks

Thanks to **memovic13** for his help during the testing and bug-fixing phase of this project.
