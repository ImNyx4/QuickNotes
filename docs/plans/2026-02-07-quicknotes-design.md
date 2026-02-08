# QuickNotes — Design Document

A lightweight Windows notes app that lives in the system tray for quick access to copy-paste snippets and longer notes.

## Core Architecture

- System tray app using Python + Tkinter + pystray
- Left-click tray icon opens the notes window
- Notes stored as JSON at `~/.quicknotes/notes.json`
- Two views: list view (all notes) and edit view (single note)

### List View

- Search bar at top, filters notes in real-time
- Each note shows title (first line) and preview snippet
- Click to open for editing, double-click to copy to clipboard
- "New Note" button, right-click context menu (Copy All, Delete)
- Notes sorted newest-first by last modified date

### Edit View

- Text area for writing/editing
- "Copy" button copies entire note to clipboard
- Back button returns to list
- Auto-saves on navigate away (debounce ~1s)

## UI & Interactions

- Window appears near tray icon (bottom-right)
- Escape or focus-loss hides window to tray
- Window size: ~400x500px, remembers last position
- Keyboard shortcuts: Ctrl+N new note, Ctrl+F focus search, Escape hide
- Visual "Copied!" feedback on copy actions

## Data Storage

- File: `~/.quicknotes/notes.json`
- Schema: `{id, content, created_at, updated_at}`
- Title derived from first line of content
- Auto-save with 1-second debounce after typing stops

## Dependencies

- `pystray` — system tray icon
- `Pillow` — required by pystray for icon images
- `tkinter` — bundled with Python

## Project Structure

```
C:\Users\Imnyx\QuickNotes\
├── quicknotes.py       # Main app (single file)
├── icon.png            # Tray icon (programmatic fallback)
├── requirements.txt    # pystray, Pillow
└── install.bat         # Installs deps + registers startup
```

## Startup Registration

- Registry key at `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
- Points to `pythonw.exe quicknotes.py`
- Toggleable from tray menu ("Start with Windows")
- "Quit" option in tray menu stops the app

## Out of Scope

- No rich text / markdown — plain text only
- No cloud sync — local only
- No categories, tags, or folders — flat list with search
- No encryption
- No compiled .exe — runs with Python directly
