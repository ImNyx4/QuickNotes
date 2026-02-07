# QuickNotes

A lightweight, terminal-styled notes app for Windows that lives in your system tray. Built for coders who need fast access to snippets, commands, and notes.

```
 $ quicknotes                    [+new] [cfg]
 ─────────────────────────────────────────────
 > grep: ___
 ─────────────────────────────────────────────
  0  deploy script
     ssh user@prod "cd /app && git pull"
     2026-02-07 14:30

  1  postgres cheatsheet
     \dt list tables, \d+ table describe
     2026-02-07 13:15
```

## Features

- **System tray app** -- click the icon to pop open, Escape to hide. Always running, never in the way.
- **CLI aesthetic** -- monospace fonts, dark terminal colors, `>` prompts, `[bracket]` buttons. Designed for developers.
- **Tabs** -- open multiple notes at the same time and switch between them. `Ctrl+W` to close a tab.
- **Instant search** -- type in the grep bar to filter notes in real-time.
- **Quick copy** -- double-click any note in the list to copy its content to clipboard instantly.
- **Line numbers** -- editor has a synced gutter like a code editor.
- **Status bar** -- shows cursor position, line/word/character count, and keyboard shortcut hints.
- **Auto-save** -- saves 1 second after you stop typing. No save button needed.
- **Dark title bar** -- uses Windows DWM API to match the title bar to the app theme. No white bar.
- **Start with Windows** -- toggle from tray menu to auto-launch on boot.
- **Fully customizable** -- change background, text, accent colors, font family, and font size from the built-in config panel.

## Screenshots

### List View
```
 $ quicknotes                    [+new] [cfg]
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
 > grep ___

  0  > my api keys
      openai: sk-... stripe: pk_live_...
      2026-02-07 14:30

  1  > docker commands
      docker ps -a, docker logs -f container
      2026-02-07 13:15
 ───────────────────────────────────────────
 2 notes                ctrl+n: new  ctrl+f: search
```

### Editor with Tabs
```
 < back                      [copy] [del]
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
 ▎ my api keys ▎ docker commands  x ▎
 ────────────────────────────────────────
  1 │ # Docker Commands
  2 │
  3 │ docker ps -a
  4 │ docker logs -f <container>
  5 │ docker exec -it <container> bash
  6 │ docker compose up -d
 ───────────────────────────────────────
 Ln 3, Col 1          6L  12W  142C  ctrl+w: close tab
```

## Download

### Standalone Exe (Recommended)

Download **`QuickNotes.exe`** from the [latest release](https://github.com/ImNyx4/QuickNotes/releases/latest). No Python needed -- just run it.

### From Source

Requires **Python 3.10+** and **Windows 10/11**.

```bash
git clone https://github.com/ImNyx4/QuickNotes.git
cd QuickNotes
pip install -r requirements.txt
python quicknotes.py
```

Or use `install.bat` for a one-click setup.

### Start with Windows

Right-click the tray icon and check **"Start with Windows"** to auto-launch on boot.

## Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| `Ctrl+N` | Create new note |
| `Ctrl+F` | Focus search bar |
| `Ctrl+W` | Close current tab |
| `Escape` | Hide window to tray |
| `Double-click` | Copy note content (in list view) |

## Configuration

Click `[cfg]` to open the settings panel. You can customize:

| Setting | Description |
|---------|-------------|
| `background` | Main background color |
| `text` | Default text color |
| `accent` | Highlight color (titles, active elements) |
| `dim/preview` | Preview text, labels |
| `borders` | Separators, timestamps, line numbers |
| `font` | Font family (e.g., `Consolas`, `JetBrains Mono`, `Cascadia Code`) |
| `size` | Font size (6-24) |

Settings are saved to `~/.quicknotes/settings.json` and persist across sessions.

## Data Storage

Notes are stored as plain JSON at `~/.quicknotes/notes.json`. No database, no cloud, no accounts. Your data stays local.

```json
[
  {
    "id": "uuid",
    "content": "your note text here",
    "created_at": "2026-02-07T14:30:00+00:00",
    "updated_at": "2026-02-07T14:30:00+00:00"
  }
]
```

## Project Structure

```
QuickNotes/
├── quicknotes.py       # Main application (single file)
├── requirements.txt    # Python dependencies
├── install.bat         # One-click Windows installer
├── LICENSE             # MIT License
└── README.md
```

## Dependencies

| Package | Purpose |
|---------|---------|
| [pystray](https://pypi.org/project/pystray/) | System tray icon |
| [Pillow](https://pypi.org/project/Pillow/) | Icon image generation |
| tkinter | GUI framework (bundled with Python) |

## License

[MIT](LICENSE)
