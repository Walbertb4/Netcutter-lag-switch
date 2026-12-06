# NetCutter

A lightweight, modern Windows utility for per-application network cutting, packet buffering, artificial latency, packet loss simulation, and passive live traffic monitoring using global keyboard and mouse hotkeys. Built for testing connection-loss handling, packet bursts, and anti-lag-switch mechanics in your own games while keeping voice chat and other apps online.

## Screenshots

<p align="center">
  <img src="images/screenshot-main.png" width="580" alt="NetCutter main interface"><br>
  <em>Main interface — dense process selector, separated Network &amp; Overlay control strips, and per-mode BOTH / OUT / IN hotkeys</em>
</p>

<table>
  <tr>
    <td align="center"><img src="images/screenshot-overlay.png" alt="NetCutter status overlay"></td>
    <td align="center"><img src="images/screenshot-traffic.png" alt="NetCutter live traffic graphs overlay"></td>
  </tr>
  <tr>
    <td align="center"><em>Per-mode status overlay (scalable &amp; click-through)</em></td>
    <td align="center"><em>Passive live OUT/IN packet rate &amp; byte-size graphs</em></td>
  </tr>
</table>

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
  - **Standard Drop (`Buffer: OFF`)** — blocks traffic in `<1ms` via a dynamic Windows Filtering Platform (WFP / `fwpuclnt.dll`) session.
  - **Packet Buffer (`Buffer: ON`)** — intercepts matching packets via WinDivert (`pydivert`), holds them in independent outbound/inbound FIFO memory queues, and flushes/sends all queued packets on release.
- **Protocol Filter (`All` / `UDP` / `TCP`)**: isolate game UDP traffic without affecting TCP/HTTP requests.
- **Max Active Time Failsafe (`Max [s] ON/OFF`)**: automatically disables all active modes and restores traffic/flushes buffers after a configurable limit (e.g. `12s`), regardless of which mode is active.
- **Customizable Overlays**:
  - Per-mode `OVL` (`ON` / `OFF`) toggles — only enabled modes appear on screen.
  - Live scaling (`70%` – `200%`), **Click-Through Lock** (`WS_EX_TRANSPARENT`), and **2nd Monitor Free-Resize Mode (`2ND MON`)** with interactive corner resize grips for large secondary-monitor dashboards.
  - **Traffic Monitor Overlay (`GRAPHS`)**: passive `WinDivert` `SNIFF` overlay (zero packet delay) displaying fixed-ceiling live graphs for `OUT` / `IN` packet rate (`0–200/s`) and packet byte sizes (`0–1500B`).
- **Full Session Persistence**: window position/size, overlay positions/scales/free-sizes/lock, hotkeys, mode parameters, protocol/buffer/max-time toggles, and saved targets are automatically saved in `%APPDATA%\NetCutter\config.json`.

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

Produces `dist\NetCutter.exe` with embedded icon (`netcutter.ico`), automatic UAC Administrator elevation, and bundled `WinDivert64.dll` / `WinDivert64.sys`.

## Scope and Intended Use

Designed for controlled testing of your own game or networked application's resilience to connection drops, packet bursts, latency, and packet loss. Not intended for use against third-party services or unauthorized systems.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.

## Special Thanks

Thanks to **memovic13** for his help during the testing and bug-fixing phase of this project.
