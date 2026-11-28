# EcksNowPlaying

**Zero-config OBS Studio Now Playing overlay with native Windows audio capture, real-time 60fps spectrum equalizer, automatic OBS scene switching, and a built-in visual Skin Creator Studio.**

No virtual audio cables, no browser audio routing hacks, and no coding required. Launch the standalone executable, paste `http://127.0.0.1:8765/` into an OBS Browser Source, and your overlay reacts immediately to whatever is playing on Windows.

---

## Key Features

- **Zero-Friction Setup:** Standalone Windows executable with a lightweight system tray controller and web dashboard.
- **Universal Track Detection:** Automatically pulls live song title, artist, playback state, and millisecond-accurate progress from **Windows Media Controls (SMTC)** (Spotify, Apple Music, Tidal, YouTube/Chrome/Edge, VLC, etc.), with automatic fallbacks for **Tuna** (`127.0.0.1:1608`) and **Snip** (`Snip_Track.txt` / `Snip_Artist.txt`).
- **Native Windows Audio Equalizer (WASAPI Loopback):** Captures Windows audio output directly with automatic gain normalization (AGC) and logarithmic dB frequency binning—equalizer bars respond smoothly whether your Windows volume is at 15% or 100%.
- **Instant Skin Hot-Swapping & Scene Rules:** Switch skins on the fly from the Windows tray icon or map specific OBS scenes to automatically swap skins via **OBS WebSocket v5**.
- **Built-in Freeform Skin Creator Studio (`/creator`):** Drag-and-drop visual editor with live audio preview, custom image/SVG uploads, and a one-click **AI Skin Prompt & Code Importer** so anyone can generate custom skins with AI and load them straight into `/skins`.
- **7 Bundled Starter Skins:**
  - **WMP Compact (Classic)** (`wmp`) — Classic Windows Media Player 9/10 metallic chassis & CRT visor
  - **Alienware Darkstar (WMP)** (`alienware-darkstar`) — Ported 2005 Skins Factory WMP11 chassis with crimson visor & side LED rails
  - **Winamp 2.x Classic** (`winamp`) — Retro slate bevels, green LCD clock, ticker, and segmented spectrum analyzer
  - **Neon Stream** (`neon`) — Cyber cyan-to-magenta gradient card
  - **Spinning Vinyl Deck** (`vinyl`) — Rotating grooved vinyl record with warm amber equalizer
  - **Minimalist Glass Pill** (`glass-pill`) — Low-profile translucent capsule for clean stream layouts
  - **CRT Phosphor Terminal** (`crt-terminal`) — Green-screen scanline terminal readout

---

## Quick Start (OBS Studio)

1. **Download & Extract:** Grab the latest `EcksNowPlaying-Windows-x64.zip` from [Releases](../../releases) and extract it anywhere (keep `EcksNowPlaying.exe` and the `skins` folder in the same directory).
2. **Launch:** Double-click `EcksNowPlaying.exe`. On first run, it will create `config.json` and open the Settings dashboard (`http://127.0.0.1:8765/settings`) in your browser.
3. **Add to OBS Studio:**
   - In OBS, click **+ (Add Source) &rarr; Browser**.
   - Set **URL** to `http://127.0.0.1:8765/` (or click **Copy URL** in Settings).
   - Set **Width** to `460` and **Height** to `460` (fits all bundled skins without clipping; hold `Alt` and drag edges in OBS to crop if desired).
   - Leave **Control audio via OBS** unchecked—EcksNowPlaying captures audio directly from Windows.
4. **Control from System Tray:** Right-click the blue equalizer icon in your Windows system tray at any time to switch active skins, reload the `/skins` folder, or open Settings / Skin Creator Studio.

---

## Automatic OBS Scene Switching

1. In OBS Studio, go to **Tools &rarr; WebSocket Server Settings** and check **Enable WebSocket server** (default port `4455`).
2. Open **Settings & Scene Rules** from the EcksNowPlaying tray menu.
3. Enter your OBS WebSocket port and password (if enabled) and click **Save & Connect to OBS**.
4. Assign any OBS scene to a specific skin—whenever you switch scenes in OBS, your Now Playing overlay transitions automatically.

---

## Creating & Installing Custom Skins

- **Install Community Skins:** Drop any skin folder containing `skin.json`, `index.html`, and `style.css` into `/skins/` and click **Reload Skins Folder** in the tray menu.
- **Visual & AI Skin Studio:** Open `http://127.0.0.1:8765/creator` (or click **Open Skin Creator** in Settings) to build skins visually, remix existing skins, or click **Copy AI Skin Prompt** to generate new skins with any AI and paste the 3 code blocks directly into the Studio.

### Declarative `data-np` Attributes
Custom skins require **zero JavaScript**. Add `data-np` attributes to standard HTML/SVG elements and the host engine automatically binds live metadata, marquee scrolling, progress bars, and 60fps audio bars:

| Attribute | Behavior |
| :--- | :--- |
| `data-np="root"` | Outermost wrapper; automatically receives `.hidden` when playback stops/pauses. |
| `data-np="title"` | Song title; automatically adds `.scrolling` when text overflows its parent container. |
| `data-np="artist"` | Artist name; automatically adds `.scrolling` when text overflows its parent container. |
| `data-np="status"` | Displays `NOW PLAYING`. |
| `data-np="progress"` | Smoothly updates `width: 0%–100%` (or SVG `x` attribute via `data-np-min-x` / `data-np-max-x`). |
| `data-np="visualizer"` | Auto-generates `<span>` bars (`data-np-bars="24"`, `data-np-max-h="36"`) and animates height at 60fps. |
| `data-np="time-elapsed"` | Formatted elapsed playback time (`m:ss`). |
| `data-np="time-total"` | Formatted total track duration (`m:ss`). |

---

## Running or Building from Source

### Run in Python (3.10+ on Windows)
```powershell
pip install -r requirements.txt
python server.py
```

### Build Standalone `.exe` with PyInstaller
```powershell
pyinstaller --noconfirm --onefile --windowed `
  --name "EcksNowPlaying" `
  --icon "app.ico" `
  --version-file "version_info.txt" `
  --collect-all winsdk `
  --collect-all obsws_python `
  --collect-all pyaudiowpatch `
  --add-data "host.html;." `
  --add-data "settings.html;." `
  --add-data "creator.html;." `
  --add-data "app.ico;." `
  --add-data "favicon.png;." `
  server.py
```
Copy `dist\EcksNowPlaying.exe` alongside the `skins` folder when packaging a release.

---

## Verifying Downloads

Because `EcksNowPlaying.exe` is an unsigned open-source release, Windows SmartScreen may display a prompt on first launch (*More info &rarr; Run anyway*). You can verify the integrity of your download against `SHA256SUMS.txt` (or the SHA-256 digest listed on the GitHub Release) in PowerShell:

```powershell
Get-FileHash .\EcksNowPlaying-Windows-x64.zip -Algorithm SHA256
```

---

## License

Open-source software — see `LICENSE` for details.