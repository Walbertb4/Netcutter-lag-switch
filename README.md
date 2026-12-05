# NetCutter

A lightweight, modern Windows utility for per-application network cutting, packet buffering, artificial latency, and packet loss simulation using global keyboard and mouse hotkeys. Built for testing connection-loss handling, packet bursts, and anti-lag-switch mechanics in your own games while keeping voice chat and other apps online.

## Screenshots

<p align="center">
  <img src="images/screenshot-main.png" width="540" alt="NetCutter main interface"><br>
  <em>Main interface — dense process selector, protocol &amp; buffer controls, overlay settings, and per-mode BOTH / OUT / IN hotkeys</em>
</p>

<p align="center">
  <img src="images/screenshot-overlay.png" alt="NetCutter on-screen overlay"><br>
  <em>Scalable, click-through on-screen overlay showing per-mode live state and timers</em>
</p>

## Features

- **Per-Application Targeting**: dense Task-Manager-style process list with live search filtering, manual `.exe` browsing, and **Save / Clear** pinned targets persisted across sessions.
- **Independent `BOTH` / `OUT` / `IN` Hotkeys per Mode**: assign different keyboard keys or mouse buttons (`Right`, `Middle`, `M4`, `M5`) to `BOTH`, `OUT`, and `IN` directions on every mode — and run multiple modes simultaneously. Right-click or press `Esc` while binding to unbind.
- **Six Network Control Modes** (all visible on one screen, no tab switching):
  - **Hold** — active while the key/button is held down, restored on release.
  - **Toggle** — each press flips between active and restored.
  - **Timed** — active for X seconds, then automatically restored.
  - **Cycle** — repeating On/Off loop in milliseconds until pressed again.
  - **Delay** — injects artificial latency (`ms`) on matching packets.
  - **Loss** — drops a configurable percentage (`%`) of matching packets.
- **Two Packet Engines**:
  - **Standard Drop (`Packet Buffer: OFF`)** — blocks traffic in `<1ms` via a dynamic Windows Filtering Platform (WFP / `fwpuclnt.dll`) session.
  - **Packet Buffer (`Packet Buffer: ON`)** — intercepts matching packets via WinDivert (`pydivert`), holds them in independent outbound/inbound FIFO memory queues, and flushes/sends all queued packets on release.
- **Protocol Filter (`All` / `UDP` / `TCP`)**: isolate game UDP traffic without affecting TCP/HTTP requests.
- **Customizable Overlay**:
  - Per-mode `OVL` (`ON` / `OFF`) toggles — only enabled modes appear on screen.
  - Live scaling (`70%` – `200%`), draggable positioning, and **Click-Through Lock** (`WS_EX_TRANSPARENT`) so mouse clicks pass straight through to your game.
- **Full Session Persistence**: window position/size, overlay position/scale/lock, hotkeys, mode parameters, protocol/buffer toggles, and saved targets are automatically saved in `%APPDATA%\NetCutter\config.json`.

## Requirements

- Windows 10 or later (64-bit)
- Python 3.10+ (only when running from source)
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

Produces `dist\NetCutter.exe` with automatic UAC Administrator elevation and bundled `WinDivert64.dll` / `WinDivert64.sys`.

## Scope and Intended Use

Designed for controlled testing of your own game or networked application's resilience to connection drops, packet bursts, latency, and packet loss. Not intended for use against third-party services or unauthorized systems.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.

## Special Thanks

Thanks to **memovic13** for his help during the testing and bug-fixing phase of this project.
