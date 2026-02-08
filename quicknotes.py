import ctypes
import json
import sys
import threading
import uuid
import winreg
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tkinter as tk
from tkinter import colorchooser

import pystray
from PIL import Image, ImageDraw

# --- Data Layer ---

DATA_DIR = Path.home() / ".quicknotes"
DATA_FILE = DATA_DIR / "notes.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
SYNC_CONFIG_FILE = DATA_DIR / "sync_config.json"

TOMBSTONE_MAX_DAYS = 30

APP_NAME = "QuickNotes"
REG_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_SETTINGS = {
    "window_x": None,
    "window_y": None,
    "bg_color": "#0d0d0d",
    "text_color": "#c8c8c8",
    "accent_color": "#00ff41",
    "dim_color": "#555555",
    "border_color": "#333333",
    "font_size": 10,
    "font_family": "Consolas",
}


def get_python_exe():
    python_dir = Path(sys.executable).parent
    pythonw = python_dir / "pythonw.exe"
    if pythonw.exists():
        return str(pythonw)
    return sys.executable


def load_notes():
    if DATA_FILE.exists():
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_notes(notes):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(notes, f, indent=2, ensure_ascii=False)


def load_settings():
    result = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            stored = json.load(f)
        result.update(stored)
    return result


def save_settings(settings):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)


DEFAULT_SYNC_CONFIG = {
    "enabled": False,
    "identity_key_public": None,
    "identity_key_secret": None,
    "peer_public_key": None,
    "peer_address": None,
    "relay_address": "relay.example.com:9876",
    "last_sync_time": None,
}


def load_sync_config():
    result = dict(DEFAULT_SYNC_CONFIG)
    if SYNC_CONFIG_FILE.exists():
        with open(SYNC_CONFIG_FILE, "r", encoding="utf-8") as f:
            stored = json.load(f)
        result.update(stored)
    return result


def save_sync_config(config):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(SYNC_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


def active_notes(notes):
    """Return only non-deleted notes."""
    return [n for n in notes if not n.get("deleted_at")]


def purge_old_tombstones(notes):
    """Remove tombstones older than TOMBSTONE_MAX_DAYS. Modifies list in place."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=TOMBSTONE_MAX_DAYS)
    cutoff_iso = cutoff.isoformat()
    notes[:] = [n for n in notes if not n.get("deleted_at") or n["deleted_at"] > cutoff_iso]


# --- Dark Title Bar (Windows DWM) ---

def set_dark_title_bar(hwnd, bg_hex):
    try:
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        bg = bg_hex.lstrip("#")
        r, g, b = int(bg[0:2], 16), int(bg[2:4], 16), int(bg[4:6], 16)
        colorref = ctypes.c_int(r | (g << 8) | (b << 16))
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(colorref), ctypes.sizeof(colorref))
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
    except Exception:
        pass


def get_hwnd(root):
    root.update_idletasks()
    return ctypes.windll.user32.GetParent(root.winfo_id())


# --- Startup Registration ---

def is_registered_startup():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_PATH, 0, winreg.KEY_READ)
        winreg.QueryValueEx(key, APP_NAME)
        winreg.CloseKey(key)
        return True
    except (FileNotFoundError, OSError):
        return False


def register_startup():
    if getattr(sys, 'frozen', False):
        cmd = f'"{sys.executable}"'
    else:
        script_path = str(Path(__file__).resolve())
        pythonw = get_python_exe()
        cmd = f'"{pythonw}" "{script_path}"'
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_PATH, 0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
        winreg.CloseKey(key)
    except OSError:
        pass


def unregister_startup():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_PATH, 0, winreg.KEY_SET_VALUE)
        winreg.DeleteValue(key, APP_NAME)
        winreg.CloseKey(key)
    except (FileNotFoundError, OSError):
        pass


# --- Tray Icon ---

def create_tray_icon_image(accent="#00ff41", bg="#0d0d0d"):
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([4, 4, 60, 60], fill=bg, outline=accent, width=2)
    draw.text((12, 18), ">_", fill=accent)
    return img


# --- Hover helper ---

def make_hoverable(widget, normal_fg, hover_fg, normal_bg=None, hover_bg=None):
    """Bind enter/leave to change colors on a label-button."""
    def on_enter(e):
        widget.config(fg=hover_fg)
        if hover_bg:
            widget.config(bg=hover_bg)
    def on_leave(e):
        widget.config(fg=normal_fg)
        if normal_bg:
            widget.config(bg=normal_bg)
    widget.bind("<Enter>", on_enter)
    widget.bind("<Leave>", on_leave)


class QuickNotesApp:
    def __init__(self):
        self.settings = load_settings()
        self.notes = load_notes()
        self.sync_config = load_sync_config()
        purge_old_tombstones(self.notes)
        save_notes(self.notes)
        self.current_note_id = None
        self.save_timer = None
        self.root = None
        self.tray_icon = None
        self.sync_manager = None
        self.is_visible = False
        self._note_id_map = {}
        self._sync_status = ""  # "", "synced", "syncing", "offline"

        self.open_tabs = []
        self._tab_content = {}

        self._build_ui()
        self._apply_dark_title_bar()
        self._start_tray()
        self._start_sync()

    # --- Theme helpers ---

    @property
    def bg(self):
        return self.settings.get("bg_color", "#0d0d0d")

    @property
    def bg2(self):
        """Slightly lighter surface for editor, cards."""
        c = self.bg.lstrip("#")
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        bump = 12
        return f"#{min(r+bump,255):02x}{min(g+bump,255):02x}{min(b+bump,255):02x}"

    @property
    def fg(self):
        return self.settings.get("text_color", "#c8c8c8")

    @property
    def accent(self):
        return self.settings.get("accent_color", "#00ff41")

    @property
    def accent_dim(self):
        """Dimmed accent for secondary elements."""
        a = self.accent.lstrip("#")
        r, g, b = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        return f"#{r//2:02x}{g//2:02x}{b//2:02x}"

    @property
    def dim(self):
        return self.settings.get("dim_color", "#555555")

    @property
    def border(self):
        return self.settings.get("border_color", "#333333")

    @property
    def font_size(self):
        return self.settings.get("font_size", 10)

    @property
    def mono(self):
        return self.settings.get("font_family", "Consolas")

    @property
    def selection_bg(self):
        a = self.accent.lstrip("#")
        r, g, b = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        return f"#{r//4:02x}{g//4:02x}{b//4:02x}"

    # --- UI Construction ---

    def _build_ui(self):
        self.root = tk.Tk()
        self.root.title("quicknotes")
        self.root.geometry("500x560")
        self.root.resizable(True, True)
        self.root.withdraw()
        self.root.minsize(380, 320)
        self.root.configure(bg=self.bg)

        self.root.protocol("WM_DELETE_WINDOW", self._hide_window)
        self.root.bind("<Escape>", lambda e: self._hide_window())
        self.root.bind("<Control-n>", lambda e: self._new_note())
        self.root.bind("<Control-f>", lambda e: self._focus_search())
        self.root.bind("<Control-w>", lambda e: self._close_current_tab())

        # Main container with left accent border
        self._accent_bar = tk.Frame(self.root, bg=self.accent, width=2)
        self._accent_bar.pack(side=tk.LEFT, fill=tk.Y)

        self._main = tk.Frame(self.root, bg=self.bg)
        self._main.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.list_frame = tk.Frame(self._main, bg=self.bg)
        self.edit_frame = tk.Frame(self._main, bg=self.bg)
        self.settings_frame = tk.Frame(self._main, bg=self.bg)

        # Status bar at bottom
        self._status_frame = tk.Frame(self._main, bg=self.bg2, height=22)
        self._status_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self._status_frame.pack_propagate(False)

        self._status_left = tk.Label(self._status_frame, text="",
                                     font=(self.mono, self.font_size - 2),
                                     bg=self.bg2, fg=self.dim, anchor="w", padx=8)
        self._status_left.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self._status_right = tk.Label(self._status_frame, text="ctrl+n: new  ctrl+f: search",
                                      font=(self.mono, self.font_size - 2),
                                      bg=self.bg2, fg=self.border, anchor="e", padx=8)
        self._status_right.pack(side=tk.RIGHT)

        self._build_list_view()
        self._build_edit_view()
        self._build_settings_view()
        self._show_list_view()

    def _apply_dark_title_bar(self):
        hwnd = get_hwnd(self.root)
        set_dark_title_bar(hwnd, self.bg)

    def _update_status(self, left="", right=""):
        sync_text = self._get_sync_statusbar_text()
        if sync_text:
            right = f"{sync_text}  {right}" if right else sync_text
        self._status_left.config(text=left)
        self._status_right.config(text=right)

    # --- List View ---

    def _build_list_view(self):
        f = self.list_frame

        # Header
        header = tk.Frame(f, bg=self.bg)
        header.pack(fill=tk.X, padx=10, pady=(10, 0))

        tk.Label(header, text="$", font=(self.mono, self.font_size + 4, "bold"),
                 bg=self.bg, fg=self.accent).pack(side=tk.LEFT)
        tk.Label(header, text=" quicknotes", font=(self.mono, self.font_size + 2),
                 bg=self.bg, fg=self.fg).pack(side=tk.LEFT)

        # Buttons with hover
        new_btn = tk.Label(header, text="[+new]", font=(self.mono, self.font_size),
                           bg=self.bg, fg="#00cccc", cursor="hand2")
        new_btn.pack(side=tk.RIGHT)
        new_btn.bind("<Button-1>", lambda e: self._new_note())
        make_hoverable(new_btn, "#00cccc", "#ffffff")

        cfg_btn = tk.Label(header, text="[cfg]", font=(self.mono, self.font_size),
                           bg=self.bg, fg=self.dim, cursor="hand2")
        cfg_btn.pack(side=tk.RIGHT, padx=(0, 10))
        cfg_btn.bind("<Button-1>", lambda e: self._show_settings_view())
        make_hoverable(cfg_btn, self.dim, self.fg)

        # Thin accent line under header
        tk.Frame(f, bg=self.accent, height=1).pack(fill=tk.X, padx=10, pady=(6, 0))

        # Search
        search_frame = tk.Frame(f, bg=self.bg)
        search_frame.pack(fill=tk.X, padx=10, pady=(8, 4))

        tk.Label(search_frame, text=">", font=(self.mono, self.font_size, "bold"),
                 bg=self.bg, fg=self.accent).pack(side=tk.LEFT)
        tk.Label(search_frame, text=" grep ", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim).pack(side=tk.LEFT)

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_note_list())
        self.search_entry = tk.Entry(search_frame, textvariable=self.search_var,
                                     font=(self.mono, self.font_size), bg=self.bg, fg=self.fg,
                                     insertbackground=self.accent, relief=tk.FLAT, border=0)
        self.search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Search underline
        tk.Frame(f, bg=self.border, height=1).pack(fill=tk.X, padx=10)

        # Notes list
        list_container = tk.Frame(f, bg=self.bg)
        list_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=(6, 6))

        self.notes_list = tk.Text(list_container, font=(self.mono, self.font_size),
                                  bg=self.bg, fg=self.fg,
                                  relief=tk.FLAT, cursor="arrow",
                                  wrap=tk.NONE, padx=2, pady=4,
                                  selectbackground=self.bg,
                                  selectforeground=self.fg,
                                  highlightthickness=0, spacing1=1, spacing3=1)
        scrollbar = tk.Scrollbar(list_container, command=self.notes_list.yview,
                                 bg=self.bg, troughcolor=self.bg,
                                 width=8, relief=tk.FLAT)
        self.notes_list.configure(yscrollcommand=scrollbar.set)
        self.notes_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self._configure_list_tags()

        self.notes_list.configure(state=tk.DISABLED)
        self.notes_list.bind("<Button-1>", self._on_note_click)
        self.notes_list.bind("<Double-Button-1>", self._on_note_double_click)
        self.notes_list.bind("<Button-3>", self._on_note_right_click)
        self.notes_list.bind("<Motion>", self._on_note_hover)
        self.notes_list.bind("<Leave>", self._on_note_leave)

    def _configure_list_tags(self):
        self.notes_list.tag_configure("idx", foreground=self.border,
                                      font=(self.mono, self.font_size - 1))
        self.notes_list.tag_configure("title", foreground=self.accent,
                                      font=(self.mono, self.font_size, "bold"))
        self.notes_list.tag_configure("preview", foreground=self.dim,
                                      font=(self.mono, self.font_size - 1))
        self.notes_list.tag_configure("time", foreground=self.border,
                                      font=(self.mono, self.font_size - 2))
        self.notes_list.tag_configure("separator", foreground=self.border,
                                      font=(self.mono, self.font_size - 2))
        self.notes_list.tag_configure("hover", background=self.selection_bg)
        self.notes_list.tag_configure("empty", foreground=self.dim,
                                      font=(self.mono, self.font_size))

    # --- Edit View ---

    def _build_edit_view(self):
        f = self.edit_frame

        # Toolbar
        toolbar = tk.Frame(f, bg=self.bg)
        toolbar.pack(fill=tk.X, padx=10, pady=(10, 0))

        back_btn = tk.Label(toolbar, text="< back", font=(self.mono, self.font_size),
                            bg=self.bg, fg="#00cccc", cursor="hand2")
        back_btn.pack(side=tk.LEFT)
        back_btn.bind("<Button-1>", lambda e: self._back_to_list())
        make_hoverable(back_btn, "#00cccc", "#ffffff")

        del_btn = tk.Label(toolbar, text="[del]", font=(self.mono, self.font_size),
                           bg=self.bg, fg="#ff3333", cursor="hand2")
        del_btn.pack(side=tk.RIGHT)
        del_btn.bind("<Button-1>", lambda e: self._delete_current_note())
        make_hoverable(del_btn, "#ff3333", "#ff6666")

        self.copy_btn = tk.Label(toolbar, text="[copy]", font=(self.mono, self.font_size),
                                 bg=self.bg, fg=self.accent, cursor="hand2")
        self.copy_btn.pack(side=tk.RIGHT, padx=(0, 12))
        self.copy_btn.bind("<Button-1>", lambda e: self._copy_current_note())
        make_hoverable(self.copy_btn, self.accent, "#ffffff")

        # Accent line
        tk.Frame(f, bg=self.accent, height=1).pack(fill=tk.X, padx=10, pady=(6, 0))

        # Tab bar
        self._tab_bar = tk.Frame(f, bg=self.bg2)
        self._tab_bar.pack(fill=tk.X, padx=10, pady=(0, 0))

        self._tab_inner = tk.Frame(self._tab_bar, bg=self.bg2)
        self._tab_inner.pack(fill=tk.X, padx=2, pady=2)

        # Thin border below tabs
        tk.Frame(f, bg=self.border, height=1).pack(fill=tk.X, padx=10)

        # Editor with line numbers
        editor_outer = tk.Frame(f, bg=self.bg)
        editor_outer.pack(fill=tk.BOTH, expand=True, padx=10, pady=(4, 6))

        # Line number gutter
        self._line_numbers = tk.Text(editor_outer, width=4,
                                     font=(self.mono, self.font_size + 1),
                                     bg=self.bg, fg=self.border,
                                     relief=tk.FLAT, state=tk.DISABLED,
                                     padx=4, pady=6, wrap=tk.NONE,
                                     highlightthickness=0,
                                     selectbackground=self.bg,
                                     selectforeground=self.border,
                                     cursor="arrow", takefocus=0)
        self._line_numbers.pack(side=tk.LEFT, fill=tk.Y)

        # Gutter separator
        tk.Frame(editor_outer, bg=self.border, width=1).pack(side=tk.LEFT, fill=tk.Y)

        # Text editor
        self.text_editor = tk.Text(editor_outer, font=(self.mono, self.font_size + 1),
                                   bg=self.bg2, fg=self.fg,
                                   insertbackground=self.accent, relief=tk.FLAT,
                                   wrap=tk.WORD, undo=True, padx=10, pady=6,
                                   selectbackground=self.selection_bg,
                                   selectforeground=self.accent,
                                   highlightthickness=0,
                                   insertwidth=2)
        text_scroll = tk.Scrollbar(editor_outer, command=self._sync_scroll,
                                   bg=self.bg, troughcolor=self.bg,
                                   width=8, relief=tk.FLAT)
        self.text_editor.configure(yscrollcommand=text_scroll.set)
        self.text_editor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        text_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.text_editor.bind("<KeyRelease>", self._on_editor_change)
        self.text_editor.bind("<ButtonRelease-1>", self._on_editor_change)
        self.text_editor.bind("<MouseWheel>", self._on_editor_scroll)

    def _sync_scroll(self, *args):
        self.text_editor.yview(*args)
        self._line_numbers.yview(*args)

    def _on_editor_scroll(self, event):
        self.root.after(1, self._sync_line_numbers)

    def _update_line_numbers(self):
        self._line_numbers.configure(state=tk.NORMAL)
        self._line_numbers.delete("1.0", tk.END)

        line_count = int(self.text_editor.index("end-1c").split(".")[0])
        lines_text = "\n".join(str(i) for i in range(1, line_count + 1))
        self._line_numbers.insert("1.0", lines_text)
        self._line_numbers.configure(state=tk.DISABLED)
        self._sync_line_numbers()

    def _sync_line_numbers(self):
        # Sync line number scroll position with editor
        self._line_numbers.yview_moveto(self.text_editor.yview()[0])

    def _on_editor_change(self, event=None):
        self._schedule_save()
        self._update_line_numbers()
        self._update_editor_status()

    def _update_editor_status(self):
        try:
            content = self.text_editor.get("1.0", tk.END).rstrip("\n")
            pos = self.text_editor.index(tk.INSERT)
            line, col = pos.split(".")
            lines = content.count("\n") + 1
            words = len(content.split()) if content.strip() else 0
            chars = len(content)
            self._update_status(
                f"Ln {line}, Col {int(col)+1}",
                f"{lines}L  {words}W  {chars}C  ctrl+w: close tab"
            )
        except tk.TclError:
            pass

    # --- Tab Bar ---

    def _refresh_tab_bar(self):
        for widget in self._tab_inner.winfo_children():
            widget.destroy()

        for i, note_id in enumerate(self.open_tabs):
            note = self._find_note(note_id)
            if not note:
                continue

            # Get title from cached content if available, otherwise note data
            content = self._tab_content.get(note_id, note["content"])
            lines = content.split("\n")
            title = lines[0][:20].strip() if lines[0].strip() else "(empty)"

            is_active = (note_id == self.current_note_id)

            tab_bg = self.bg2 if not is_active else self.bg
            tab_fg = self.accent if is_active else self.dim

            tab_frame = tk.Frame(self._tab_inner, bg=tab_bg)
            tab_frame.pack(side=tk.LEFT, padx=(0, 1))

            # Active indicator (accent underline)
            if is_active:
                tk.Frame(tab_frame, bg=self.accent, height=2).pack(fill=tk.X, side=tk.TOP)

            tab_content = tk.Frame(tab_frame, bg=tab_bg)
            tab_content.pack(fill=tk.BOTH, expand=True)

            tab_label = tk.Label(tab_content, text=f" {title} ",
                                 font=(self.mono, self.font_size - 1),
                                 bg=tab_bg, fg=tab_fg, cursor="hand2", pady=2)
            tab_label.pack(side=tk.LEFT)
            tab_label.bind("<Button-1>", lambda e, nid=note_id: self._switch_tab(nid))

            close_label = tk.Label(tab_content, text=" x ",
                                   font=(self.mono, self.font_size - 2),
                                   bg=tab_bg, fg=self.border, cursor="hand2", pady=2)
            close_label.pack(side=tk.LEFT)
            close_label.bind("<Button-1>", lambda e, nid=note_id: self._close_tab(nid))
            make_hoverable(close_label, self.border, "#ff3333", tab_bg, tab_bg)

    def _open_tab(self, note_id):
        self._stash_current_tab()
        if note_id not in self.open_tabs:
            self.open_tabs.append(note_id)
        self.current_note_id = note_id
        self._load_tab_content(note_id)
        self._refresh_tab_bar()
        self._update_line_numbers()
        self._update_editor_status()

    def _switch_tab(self, note_id):
        if note_id == self.current_note_id:
            return
        self._stash_current_tab()
        self.current_note_id = note_id
        self._load_tab_content(note_id)
        self._refresh_tab_bar()
        self._update_line_numbers()
        self._update_editor_status()

    def _close_tab(self, note_id):
        if note_id == self.current_note_id:
            self._save_tab_to_note(note_id)

        if note_id in self.open_tabs:
            self.open_tabs.remove(note_id)
        self._tab_content.pop(note_id, None)

        if not self.open_tabs:
            self.current_note_id = None
            self._show_list_view()
            return

        if note_id == self.current_note_id:
            self.current_note_id = self.open_tabs[-1]
            self._load_tab_content(self.current_note_id)
            self._update_line_numbers()
            self._update_editor_status()

        self._refresh_tab_bar()

    def _close_current_tab(self):
        if self.current_note_id and self.edit_frame.winfo_ismapped():
            self._close_tab(self.current_note_id)

    def _stash_current_tab(self):
        if self.current_note_id is None:
            return
        try:
            content = self.text_editor.get("1.0", tk.END).rstrip("\n")
        except tk.TclError:
            return
        self._tab_content[self.current_note_id] = content
        note = self._find_note(self.current_note_id)
        if note:
            note["content"] = content
            note["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._save_and_sync(self.current_note_id)

    def _load_tab_content(self, note_id):
        self.text_editor.delete("1.0", tk.END)
        if note_id in self._tab_content:
            content = self._tab_content[note_id]
        else:
            note = self._find_note(note_id)
            content = note["content"] if note else ""
        self.text_editor.insert("1.0", content)
        self.text_editor.focus_set()

    def _save_tab_to_note(self, note_id):
        note = self._find_note(note_id)
        if not note:
            return
        try:
            content = self.text_editor.get("1.0", tk.END).rstrip("\n")
        except tk.TclError:
            return
        note["content"] = content
        note["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._tab_content[note_id] = content
        self._save_and_sync(note_id)

    # --- Settings View ---

    def _build_settings_view(self):
        f = self.settings_frame

        toolbar = tk.Frame(f, bg=self.bg)
        toolbar.pack(fill=tk.X, padx=10, pady=(10, 0))

        back = tk.Label(toolbar, text="< back", font=(self.mono, self.font_size),
                        bg=self.bg, fg="#00cccc", cursor="hand2")
        back.pack(side=tk.LEFT)
        back.bind("<Button-1>", lambda e: self._close_settings())
        make_hoverable(back, "#00cccc", "#ffffff")

        tk.Label(toolbar, text="  $ config", font=(self.mono, self.font_size + 2, "bold"),
                 bg=self.bg, fg=self.accent).pack(side=tk.LEFT)

        tk.Frame(f, bg=self.accent, height=1).pack(fill=tk.X, padx=10, pady=(6, 8))

        # Settings in a scrollable frame
        canvas = tk.Canvas(f, bg=self.bg, highlightthickness=0)
        canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

        inner = tk.Frame(canvas, bg=self.bg)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        self._setting_widgets = {}

        # Section header
        tk.Label(inner, text="  colors", font=(self.mono, self.font_size, "bold"),
                 bg=self.bg, fg=self.fg).pack(fill=tk.X, pady=(0, 4), anchor="w")

        color_options = [
            ("bg_color", "background"),
            ("text_color", "text"),
            ("accent_color", "accent"),
            ("dim_color", "dim/preview"),
            ("border_color", "borders"),
        ]

        for key, label in color_options:
            row = tk.Frame(inner, bg=self.bg)
            row.pack(fill=tk.X, pady=3, padx=6)

            tk.Label(row, text=f"{label}", font=(self.mono, self.font_size),
                     bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)

            color_val = self.settings.get(key, DEFAULT_SETTINGS[key])

            # Color preview bar
            swatch = tk.Frame(row, bg=color_val, width=20, height=16, cursor="hand2")
            swatch.pack(side=tk.LEFT, padx=(4, 6))
            swatch.pack_propagate(False)

            val_label = tk.Label(row, text=color_val, font=(self.mono, self.font_size),
                                 bg=self.bg, fg=self.fg, cursor="hand2")
            val_label.pack(side=tk.LEFT)

            def bind_pick(s=swatch, v=val_label, k=key):
                def handler(e):
                    self._pick_color_v2(k, s, v)
                s.bind("<Button-1>", handler)
                v.bind("<Button-1>", handler)
            bind_pick()

            self._setting_widgets[key] = (swatch, val_label)

        # Separator
        tk.Frame(inner, bg=self.border, height=1).pack(fill=tk.X, padx=6, pady=8)

        # Font section
        tk.Label(inner, text="  typography", font=(self.mono, self.font_size, "bold"),
                 bg=self.bg, fg=self.fg).pack(fill=tk.X, pady=(0, 4), anchor="w")

        font_row = tk.Frame(inner, bg=self.bg)
        font_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(font_row, text="font", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._font_var = tk.StringVar(value=self.settings.get("font_family", "Consolas"))
        tk.Entry(font_row, textvariable=self._font_var,
                 font=(self.mono, self.font_size), bg=self.bg2, fg=self.fg,
                 insertbackground=self.accent, relief=tk.FLAT,
                 width=18, border=0).pack(side=tk.LEFT, padx=(4, 0), ipady=2)

        size_row = tk.Frame(inner, bg=self.bg)
        size_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(size_row, text="size", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._size_var = tk.StringVar(value=str(self.settings.get("font_size", 10)))
        tk.Entry(size_row, textvariable=self._size_var,
                 font=(self.mono, self.font_size), bg=self.bg2, fg=self.fg,
                 insertbackground=self.accent, relief=tk.FLAT,
                 width=4, border=0).pack(side=tk.LEFT, padx=(4, 0), ipady=2)

        # Separator
        tk.Frame(inner, bg=self.border, height=1).pack(fill=tk.X, padx=6, pady=8)

        # Sync section
        tk.Label(inner, text="  sync", font=(self.mono, self.font_size, "bold"),
                 bg=self.bg, fg=self.fg).pack(fill=tk.X, pady=(0, 4), anchor="w")

        # Status
        status_row = tk.Frame(inner, bg=self.bg)
        status_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(status_row, text="status", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._sync_status_label = tk.Label(status_row, text=self._get_sync_status_display(),
                                            font=(self.mono, self.font_size),
                                            bg=self.bg, fg=self.dim)
        self._sync_status_label.pack(side=tk.LEFT)

        # Device code
        code_row = tk.Frame(inner, bg=self.bg)
        code_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(code_row, text="device code", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        device_code = self.sync_manager.device_code if self.sync_manager else "------"
        self._device_code_label = tk.Label(code_row, text=device_code,
                                            font=(self.mono, self.font_size, "bold"),
                                            bg=self.bg, fg=self.accent)
        self._device_code_label.pack(side=tk.LEFT)

        # Your IP
        ip_row = tk.Frame(inner, bg=self.bg)
        ip_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(ip_row, text="your ip", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        ext_ip = "unknown"
        if self.sync_manager and self.sync_manager.external_ip:
            ext_ip = self.sync_manager.external_ip
        self._sync_ip_label = tk.Label(ip_row, text=ext_ip,
                                        font=(self.mono, self.font_size),
                                        bg=self.bg, fg=self.fg)
        self._sync_ip_label.pack(side=tk.LEFT)

        # Peer code input
        pcode_row = tk.Frame(inner, bg=self.bg)
        pcode_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(pcode_row, text="peer code", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._peer_code_var = tk.StringVar(value=self.sync_config.get("peer_code", ""))
        tk.Entry(pcode_row, textvariable=self._peer_code_var,
                 font=(self.mono, self.font_size), bg=self.bg2, fg=self.fg,
                 insertbackground=self.accent, relief=tk.FLAT,
                 width=10, border=0).pack(side=tk.LEFT, padx=(4, 0), ipady=2)

        # Peer address input
        paddr_row = tk.Frame(inner, bg=self.bg)
        paddr_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(paddr_row, text="peer address", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._peer_addr_var = tk.StringVar(value=self.sync_config.get("peer_address", "") or "")
        tk.Entry(paddr_row, textvariable=self._peer_addr_var,
                 font=(self.mono, self.font_size), bg=self.bg2, fg=self.fg,
                 insertbackground=self.accent, relief=tk.FLAT,
                 width=22, border=0).pack(side=tk.LEFT, padx=(4, 0), ipady=2)

        # Relay address input
        relay_row = tk.Frame(inner, bg=self.bg)
        relay_row.pack(fill=tk.X, pady=3, padx=6)
        tk.Label(relay_row, text="relay", font=(self.mono, self.font_size),
                 bg=self.bg, fg=self.dim, width=12, anchor="w").pack(side=tk.LEFT)
        self._relay_var = tk.StringVar(value=self.sync_config.get("relay_address", "relay.example.com:9876"))
        tk.Entry(relay_row, textvariable=self._relay_var,
                 font=(self.mono, self.font_size), bg=self.bg2, fg=self.fg,
                 insertbackground=self.accent, relief=tk.FLAT,
                 width=22, border=0).pack(side=tk.LEFT, padx=(4, 0), ipady=2)

        # Sync action buttons
        sync_btn_row = tk.Frame(inner, bg=self.bg)
        sync_btn_row.pack(fill=tk.X, pady=4, padx=6)

        if not self.sync_config.get("enabled"):
            enable_btn = tk.Label(sync_btn_row, text="[enable sync]",
                                   font=(self.mono, self.font_size, "bold"),
                                   bg=self.bg, fg=self.accent, cursor="hand2")
            enable_btn.pack(side=tk.LEFT)
            enable_btn.bind("<Button-1>", lambda e: self._enable_sync())
            make_hoverable(enable_btn, self.accent, "#ffffff")
        else:
            pair_btn = tk.Label(sync_btn_row, text="[pair]",
                                 font=(self.mono, self.font_size, "bold"),
                                 bg=self.bg, fg=self.accent, cursor="hand2")
            pair_btn.pack(side=tk.LEFT)
            pair_btn.bind("<Button-1>", lambda e: self._pair_sync())
            make_hoverable(pair_btn, self.accent, "#ffffff")

            disc_btn = tk.Label(sync_btn_row, text="[disconnect]",
                                 font=(self.mono, self.font_size),
                                 bg=self.bg, fg="#ff3333", cursor="hand2")
            disc_btn.pack(side=tk.LEFT, padx=(12, 0))
            disc_btn.bind("<Button-1>", lambda e: self._disconnect_sync())
            make_hoverable(disc_btn, "#ff3333", "#ff6666")

            disable_btn = tk.Label(sync_btn_row, text="[disable sync]",
                                    font=(self.mono, self.font_size),
                                    bg=self.bg, fg=self.dim, cursor="hand2")
            disable_btn.pack(side=tk.LEFT, padx=(12, 0))
            disable_btn.bind("<Button-1>", lambda e: self._disable_sync())
            make_hoverable(disable_btn, self.dim, "#ff3333")

        # Separator before action buttons
        tk.Frame(inner, bg=self.border, height=1).pack(fill=tk.X, padx=6, pady=8)

        # Action buttons
        btn_row = tk.Frame(inner, bg=self.bg)
        btn_row.pack(fill=tk.X, pady=4, padx=6)

        apply_btn = tk.Label(btn_row, text="[apply]", font=(self.mono, self.font_size, "bold"),
                             bg=self.bg, fg=self.accent, cursor="hand2")
        apply_btn.pack(side=tk.LEFT)
        apply_btn.bind("<Button-1>", lambda e: self._apply_settings())
        make_hoverable(apply_btn, self.accent, "#ffffff")

        reset_btn = tk.Label(btn_row, text="[reset defaults]", font=(self.mono, self.font_size),
                             bg=self.bg, fg="#ff3333", cursor="hand2")
        reset_btn.pack(side=tk.LEFT, padx=(20, 0))
        reset_btn.bind("<Button-1>", lambda e: self._reset_settings())
        make_hoverable(reset_btn, "#ff3333", "#ff6666")

    def _pick_color_v2(self, settings_key, swatch_frame, val_label):
        current = self.settings.get(settings_key, "#000000")
        result = colorchooser.askcolor(color=current, title=f"Pick {settings_key}")
        if result and result[1]:
            hex_val = result[1]
            self.settings[settings_key] = hex_val
            swatch_frame.config(bg=hex_val)
            val_label.config(text=hex_val)

    def _contrast_fg(self, hex_color):
        c = hex_color.lstrip("#")
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        luminance = (0.299 * r + 0.587 * g + 0.114 * b)
        return "#000000" if luminance > 128 else "#ffffff"

    def _apply_settings(self):
        self.settings["font_family"] = self._font_var.get().strip() or "Consolas"
        try:
            self.settings["font_size"] = max(6, min(24, int(self._size_var.get())))
        except ValueError:
            self.settings["font_size"] = 10
        save_settings(self.settings)
        self._rebuild_ui()

    def _reset_settings(self):
        wx = self.settings.get("window_x")
        wy = self.settings.get("window_y")
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings["window_x"] = wx
        self.settings["window_y"] = wy
        save_settings(self.settings)
        self._rebuild_ui()

    def _rebuild_ui(self):
        for widget in self.root.winfo_children():
            widget.destroy()
        self.root.configure(bg=self.bg)

        self._accent_bar = tk.Frame(self.root, bg=self.accent, width=2)
        self._accent_bar.pack(side=tk.LEFT, fill=tk.Y)
        self._main = tk.Frame(self.root, bg=self.bg)
        self._main.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._status_frame = tk.Frame(self._main, bg=self.bg2, height=22)
        self._status_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self._status_frame.pack_propagate(False)
        self._status_left = tk.Label(self._status_frame, text="",
                                     font=(self.mono, self.font_size - 2),
                                     bg=self.bg2, fg=self.dim, anchor="w", padx=8)
        self._status_left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._status_right = tk.Label(self._status_frame, text="",
                                      font=(self.mono, self.font_size - 2),
                                      bg=self.bg2, fg=self.border, anchor="e", padx=8)
        self._status_right.pack(side=tk.RIGHT)

        self.list_frame = tk.Frame(self._main, bg=self.bg)
        self.edit_frame = tk.Frame(self._main, bg=self.bg)
        self.settings_frame = tk.Frame(self._main, bg=self.bg)
        self._build_list_view()
        self._build_edit_view()
        self._build_settings_view()
        self._show_list_view()
        self._apply_dark_title_bar()

    # --- View Switching ---

    def _show_list_view(self):
        self._stash_current_tab()
        self.edit_frame.pack_forget()
        self.settings_frame.pack_forget()
        self.list_frame.pack(fill=tk.BOTH, expand=True)
        self._refresh_note_list()
        n = len(active_notes(self.notes))
        self._update_status(f"{n} note{'s' if n != 1 else ''}", "ctrl+n: new  ctrl+f: search")

    def _show_edit_view(self, note_id):
        self.list_frame.pack_forget()
        self.settings_frame.pack_forget()
        self.edit_frame.pack(fill=tk.BOTH, expand=True)
        self._open_tab(note_id)

    def _show_settings_view(self):
        self._stash_current_tab()
        self.list_frame.pack_forget()
        self.edit_frame.pack_forget()
        self.settings_frame.pack(fill=tk.BOTH, expand=True)
        self._update_status("settings", "click swatches to pick colors")

    def _close_settings(self):
        self.settings_frame.pack_forget()
        if self.open_tabs:
            self.edit_frame.pack(fill=tk.BOTH, expand=True)
            self._refresh_tab_bar()
            self._update_editor_status()
        else:
            self._show_list_view()

    # --- Note List ---

    def _refresh_note_list(self):
        self._note_id_map = {}

        query = self.search_var.get().lower().strip()
        visible = active_notes(self.notes)
        filtered = [n for n in visible
                    if not query or query in n["content"].lower()]
        filtered.sort(key=lambda n: n.get("updated_at", ""), reverse=True)

        self.notes_list.configure(state=tk.NORMAL)
        self.notes_list.delete("1.0", tk.END)

        if not filtered:
            self.notes_list.insert(tk.END, "\n")
            self.notes_list.insert(tk.END, "    no notes found.\n", "empty")
            self.notes_list.insert(tk.END, "\n")
            self.notes_list.insert(tk.END, "    press ctrl+n to create one.\n", "empty")
            self.notes_list.insert(tk.END, "    double-click to copy a note.\n", "empty")
            self.notes_list.configure(state=tk.DISABLED)
            return

        for i, note in enumerate(filtered):
            content = note["content"]
            lines = content.split("\n")
            title = lines[0][:50] if lines[0].strip() else "(empty)"
            preview = " ".join(lines[1:3])[:60] if len(lines) > 1 else ""

            start_line = int(self.notes_list.index(tk.END).split(".")[0]) - 1

            # Index number + title
            idx = f" {i:>2}  "
            self.notes_list.insert(tk.END, idx, "idx")
            self.notes_list.insert(tk.END, f"{title}\n", "title")

            # Preview
            if preview:
                self.notes_list.insert(tk.END, f"      {preview}\n", "preview")

            # Timestamp
            updated = note.get("updated_at", "")
            if updated:
                try:
                    dt = datetime.fromisoformat(updated)
                    time_str = dt.strftime("%Y-%m-%d %H:%M")
                except ValueError:
                    time_str = ""
                if time_str:
                    self.notes_list.insert(tk.END, f"      {time_str}\n", "time")

            end_line = int(self.notes_list.index(tk.END).split(".")[0]) - 1

            for ln in range(start_line, end_line + 1):
                self._note_id_map[ln] = note["id"]

            # Space between notes
            if i < len(filtered) - 1:
                self.notes_list.insert(tk.END, "\n")

        self.notes_list.configure(state=tk.DISABLED)

    def _get_note_id_at_event(self, event):
        index = self.notes_list.index(f"@{event.x},{event.y}")
        line = int(index.split(".")[0])
        return self._note_id_map.get(line)

    def _on_note_click(self, event):
        note_id = self._get_note_id_at_event(event)
        if note_id:
            self._show_edit_view(note_id)
        return "break"

    def _on_note_double_click(self, event):
        note_id = self._get_note_id_at_event(event)
        if note_id:
            note = self._find_note(note_id)
            if note:
                self._copy_to_clipboard(note["content"])
        return "break"

    def _on_note_right_click(self, event):
        note_id = self._get_note_id_at_event(event)
        if not note_id:
            return
        note = self._find_note(note_id)
        if not note:
            return
        menu = tk.Menu(self.root, tearoff=0, bg=self.bg2, fg=self.fg,
                       activebackground=self.selection_bg, activeforeground=self.accent,
                       font=(self.mono, self.font_size - 1), relief=tk.FLAT, borderwidth=1)
        menu.add_command(label="  copy  ", command=lambda: self._copy_to_clipboard(note["content"]))
        menu.add_command(label="  delete  ", command=lambda: self._delete_note(note["id"]))
        menu.tk_popup(event.x_root, event.y_root)

    def _on_note_hover(self, event):
        self.notes_list.tag_remove("hover", "1.0", tk.END)
        note_id = self._get_note_id_at_event(event)
        if not note_id:
            return
        for ln, nid in self._note_id_map.items():
            if nid == note_id:
                self.notes_list.tag_add("hover", f"{ln}.0", f"{ln}.end")

    def _on_note_leave(self, event):
        self.notes_list.tag_remove("hover", "1.0", tk.END)

    # --- Note Operations ---

    def _new_note(self):
        now = datetime.now(timezone.utc).isoformat()
        note = {
            "id": str(uuid.uuid4()),
            "content": "",
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }
        self.notes.insert(0, note)
        self._save_and_sync(note["id"])
        self._show_edit_view(note["id"])

    def _find_note(self, note_id):
        for note in self.notes:
            if note["id"] == note_id and not note.get("deleted_at"):
                return note
        return None

    def _find_note_including_deleted(self, note_id):
        for note in self.notes:
            if note["id"] == note_id:
                return note
        return None

    def _save_and_sync(self, changed_note_id=None, deleted=False):
        save_notes(self.notes)
        if self.sync_manager and self.sync_manager.is_connected:
            if deleted:
                note = self._find_note_including_deleted(changed_note_id)
                if note:
                    self.sync_manager.send_delete(changed_note_id, note["deleted_at"])
            elif changed_note_id:
                note = self._find_note(changed_note_id)
                if note:
                    self.sync_manager.send_update(note)

    def _back_to_list(self):
        self._stash_current_tab()
        self._show_list_view()

    def _save_current_note(self):
        if self.current_note_id is None:
            return
        self._save_tab_to_note(self.current_note_id)

    def _schedule_save(self, event=None):
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
        self.save_timer = self.root.after(1000, self._save_current_note)

    def _delete_current_note(self):
        if self.current_note_id:
            nid = self.current_note_id
            if nid in self.open_tabs:
                self.open_tabs.remove(nid)
            self._tab_content.pop(nid, None)
            note = self._find_note_including_deleted(nid)
            if note:
                note["deleted_at"] = datetime.now(timezone.utc).isoformat()
            self._save_and_sync(nid, deleted=True)
            self.current_note_id = None

            if self.open_tabs:
                self.current_note_id = self.open_tabs[-1]
                self._load_tab_content(self.current_note_id)
                self._refresh_tab_bar()
                self._update_line_numbers()
                self._update_editor_status()
            else:
                self._show_list_view()

    def _delete_note(self, note_id):
        if note_id in self.open_tabs:
            self.open_tabs.remove(note_id)
        self._tab_content.pop(note_id, None)
        note = self._find_note_including_deleted(note_id)
        if note:
            note["deleted_at"] = datetime.now(timezone.utc).isoformat()
        self._save_and_sync(note_id, deleted=True)
        if self.current_note_id == note_id:
            self.current_note_id = None
        self._refresh_note_list()

    def _copy_current_note(self):
        content = self.text_editor.get("1.0", tk.END).rstrip("\n")
        self._copy_to_clipboard(content)
        original = self.copy_btn.cget("text")
        self.copy_btn.config(text="[copied!]", fg=self.fg)
        self.root.after(1200, lambda: self.copy_btn.config(text=original, fg=self.accent))

    def _copy_to_clipboard(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()

    # --- Window Management ---

    def _show_window(self):
        if self.is_visible:
            self._hide_window()
            return

        x = self.settings.get("window_x")
        y = self.settings.get("window_y")
        if x is not None and y is not None:
            self.root.geometry(f"+{x}+{y}")

        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.is_visible = True

    def _hide_window(self):
        try:
            self.settings["window_x"] = self.root.winfo_x()
            self.settings["window_y"] = self.root.winfo_y()
            save_settings(self.settings)
        except tk.TclError:
            pass
        self._stash_current_tab()
        self.root.withdraw()
        self.is_visible = False

    def _focus_search(self):
        if self.list_frame.winfo_ismapped():
            self.search_entry.focus_set()
            self.search_entry.select_range(0, tk.END)

    # --- System Tray ---

    def _start_tray(self):
        icon_image = create_tray_icon_image(self.accent, self.bg)

        def toggle_startup(icon, item):
            if is_registered_startup():
                unregister_startup()
            else:
                register_startup()

        menu = pystray.Menu(
            pystray.MenuItem("Open", lambda icon, item: self.root.after(0, self._show_window),
                             default=True),
            pystray.MenuItem("Start with Windows",
                             toggle_startup,
                             checked=lambda item: is_registered_startup()),
            pystray.MenuItem("Quit", self._quit_app),
        )

        self.tray_icon = pystray.Icon(APP_NAME, icon_image, APP_NAME, menu)
        tray_thread = threading.Thread(target=self.tray_icon.run, daemon=True)
        tray_thread.start()

    # --- Sync ---

    def _start_sync(self):
        if not self.sync_config.get("enabled"):
            return
        try:
            from sync import SyncManager
            self.sync_manager = SyncManager(
                config=self.sync_config,
                get_notes=lambda: list(self.notes),
                set_notes=self._set_notes_from_sync,
                save_config=save_sync_config,
                ui_callback=self._on_sync_event,
            )
            self.sync_manager.start()
            self._sync_status = "offline"
        except ImportError:
            pass

    def _set_notes_from_sync(self, notes):
        """Called from sync thread to update notes."""
        self.notes = notes
        save_notes(self.notes)

    def _on_sync_event(self, action, data):
        """Called from sync thread — schedule UI update on main thread."""
        self.root.after(0, lambda: self._handle_sync_event(action, data))

    def _handle_sync_event(self, action, data):
        if action == "status":
            self._sync_status = data
            self._update_sync_status_display()
        elif action == "notes_updated":
            self._on_remote_sync()

    def _on_remote_sync(self):
        """Refresh UI after remote changes arrived."""
        self.notes = load_notes()
        if self.list_frame.winfo_ismapped():
            self._refresh_note_list()
        elif self.edit_frame.winfo_ismapped():
            self._refresh_tab_bar()
            # Reload current note if it was updated remotely
            if self.current_note_id:
                note = self._find_note(self.current_note_id)
                if note:
                    cached = self._tab_content.get(self.current_note_id)
                    if cached != note["content"]:
                        self._tab_content[self.current_note_id] = note["content"]
                        self._load_tab_content(self.current_note_id)
                        self._update_line_numbers()

    def _get_sync_status_display(self):
        if not self.sync_config.get("enabled"):
            return "disabled"
        s = self._sync_status
        if s == "synced":
            return "\u25cf connected"
        elif s == "syncing":
            return "\u25cc syncing..."
        elif s == "offline":
            return "\u25cb disconnected"
        return "\u25cb disabled"

    def _update_sync_status_display(self):
        try:
            self._sync_status_label.config(
                text=self._get_sync_status_display(),
                fg=self.accent if self._sync_status == "synced" else self.dim,
            )
        except (AttributeError, tk.TclError):
            pass

    def _get_sync_statusbar_text(self):
        if not self.sync_config.get("enabled"):
            return ""
        s = self._sync_status
        if s == "synced":
            return "\u21c4 synced"
        elif s == "syncing":
            return "\u21c4 syncing..."
        elif s == "offline":
            return "\u21c4 offline"
        return ""

    def _enable_sync(self):
        self.sync_config["enabled"] = True
        save_sync_config(self.sync_config)
        self._start_sync()
        self._rebuild_ui()

    def _disable_sync(self):
        if self.sync_manager:
            self.sync_manager.stop()
            self.sync_manager = None
        self.sync_config["enabled"] = False
        self._sync_status = ""
        save_sync_config(self.sync_config)
        self._rebuild_ui()

    def _pair_sync(self):
        peer_code = self._peer_code_var.get().strip()
        peer_addr = self._peer_addr_var.get().strip()
        relay_addr = self._relay_var.get().strip()

        self.sync_config["peer_code"] = peer_code
        self.sync_config["peer_address"] = peer_addr
        self.sync_config["relay_address"] = relay_addr
        save_sync_config(self.sync_config)

        if self.sync_manager and peer_code:
            self.sync_manager.set_peer(peer_code, peer_addr)

    def _disconnect_sync(self):
        if self.sync_manager:
            self.sync_manager.disconnect_peer()
        self._sync_status = "offline"
        self._update_sync_status_display()

    def _quit_app(self, icon=None, item=None):
        self._stash_current_tab()
        if self.sync_manager:
            self.sync_manager.stop()
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.after(0, self.root.destroy)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    if "--register-startup" in sys.argv:
        register_startup()
    else:
        app = QuickNotesApp()
        app.run()
