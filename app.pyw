#!/usr/bin/env python3w
"""Hermes Free Model Monitor - tiny window that follows the installed Hermes skin."""
import ctypes
import datetime
import json
import os
import re
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from tkinter import messagebox, ttk

import alerts
import bubbles
import hermes_state
import hf_core
import nous_core
import theme

APP_NAME = "HFMM-beta"

FONT = "Segoe UI"
SZ_TITLE = 20
SZ_TREE = 14
SZ_HEAD = 13

COLS = ("Model", "Context", "Inputs", "Output", "Released", "Flags", "Source")
WIDTHS = {"Model": 360, "Context": 110, "Inputs": 160, "Output": 110,
          "Released": 110, "Flags": 200, "Source": 120}
CFG_COLS = ("Role", "Model", "Status", "Last error", "Calls")
CFG_WIDTHS = {"Role": 130, "Model": 250, "Status": 250, "Last error": 300, "Calls": 50}
PROMO_COLS = ("Model", "Context", "Inputs", "Output", "Leaves", "Reason", "Source")
PROMO_WIDTHS = {"Model": 360, "Context": 110, "Inputs": 140, "Output": 100,
                "Leaves": 150, "Reason": 150, "Source": 120}
NO_EXPIRY_TEXT = "none listed"

SZ_INFO = 14
SZ_POPUP = 14        # Additional info popup body
SZ_POPUP_META = 13   # Additional info popup meta lines

OPENROUTER_SIGNUP_URL = "https://openrouter.ai/sign-up"
OPENROUTER_KEYS_URL = "https://openrouter.ai/keys"

MODELS_REFRESH_MS = 15 * 60 * 1000
DEEP_REFRESH_MS = 4 * 60 * 60 * 1000
POLL_MS = 3000
UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_state.json")


def load_ui_state():
    try:
        with open(UI_FILE, encoding="utf-8") as fh:
            state = json.load(fh)
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {}


def save_ui_state(state):
    try:
        with open(UI_FILE, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    except OSError:
        pass


# ---------- one copy at a time ----------

SINGLE_INSTANCE_MUTEX = "HFMM-single-instance"
ERROR_ALREADY_EXISTS = 183
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_USER32 = ctypes.WinDLL("user32", use_last_error=True)
# Keeps the mutex handle alive: dropping it would release the lock.
_MUTEX_HELD = []


def _bring_to_front(title):
    """Restore and focus an existing HFMM window (best effort)."""
    hwnd = _USER32.FindWindowW(None, title)
    if not hwnd:
        return False
    if _USER32.IsIconic(hwnd):
        _USER32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # SetForegroundWindow refuses a process that does not own the foreground;
    # attaching the two input queues for the call is the standard workaround.
    foreground = _USER32.GetForegroundWindow()
    if foreground:
        other_thread = _USER32.GetWindowThreadProcessId(foreground, None)
        mine = _KERNEL32.GetCurrentThreadId()
        if other_thread != mine:
            _USER32.AttachThreadInput(other_thread, mine, True)
            _USER32.BringWindowToTop(hwnd)
            _USER32.SetForegroundWindow(hwnd)
            _USER32.AttachThreadInput(other_thread, mine, False)
            return True
    _USER32.BringWindowToTop(hwnd)
    _USER32.SetForegroundWindow(hwnd)
    return True


def _single_instance_gate():
    """True when this process may run; False when another copy already is.

    A second copy raises the first one's window and exits silently. Fails open:
    if the mutex cannot be created, let the app run rather than lock it out.
    """
    if os.name != "nt":
        return True
    handle = _KERNEL32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    if not handle:
        return True
    if ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
        _MUTEX_HELD.append(handle)
        return True
    _KERNEL32.CloseHandle(handle)
    _bring_to_front(APP_NAME)
    return False


def _plain(text):
    """Undo the newlines the config table wraps its cells with."""
    return str(text).replace("\n", " ")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.minsize(960, 540)
        self.ui = load_ui_state()
        self._apply_geometry()
        self._geom_after_id = None
        self.bind("<Configure>", self._on_resize)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.models = []
        self.promo_models = []
        self.cfg_rows = []
        self.fallback_entries = []
        self._fallback_busy = False
        self._fb_rows = []
        self._fb_chain = {}
        self._drag_fb = None
        self.usage_data = {"counts": {}, "fallbacks": [], "last": None}
        self._fallback_counts = None
        self.trouble_data = {}
        self.limits_data = {}
        self._scroll_sync_after_id = None
        self._cfg_fit_after_id = None
        self._closing = False
        self.palette = dict(theme.FALLBACK_PALETTE)
        self.meta = {}
        self.catalog_meta = {}
        self.catalog_lookup = {}
        self.choice = theme.load_choice()
        self.skins = ["Auto (follow Hermes)"] + theme.skin_names()
        self.selected_slug = None
        self._last_alerted_active = None
        self._flash_after_id = None
        self.alert_history = []
        self._empty_frames = {}
        self.bubbles = None
        self._busy = False
        self._models_after_id = None
        self._deep_after_id = None
        self._poll_id = None
        self.combo_var = tk.StringVar()
        self.auto_models_var = tk.BooleanVar(value=bool(self.ui.get("auto_models")))
        self.deep_var = tk.BooleanVar(value=bool(self.ui.get("deep")))
        self._measure_font = tkfont.Font(family=FONT, size=SZ_TREE)

        palette, meta = theme.resolve(self.choice)
        self.palette, self.meta = palette, meta
        self.configure(bg=self.palette["bg"])
        self._style()
        self.bubbles = bubbles.BubbleStack(
            self, lambda: self.palette,
            anchor=lambda: getattr(self, "nb", None),
        )
        self._build_ui()
        self._sync_combo()
        if hermes_state.hermes_running():
            self.after(200, self.refresh)
        else:
            self._show_hermes_missing()
        self._apply_timers()
        self._schedule_poll()

    def _show_hermes_missing(self):
        """Startup gate: HFMM reads Hermes's live config and logs, so Hermes
        has to be open. Dark sheet, matching the window's own palette."""
        p = self.palette
        win = tk.Toplevel(self)
        win.title("Hermes Agent is not running")
        win.configure(bg=p["bg"])
        win.resizable(False, False)
        win.transient(self)
        win.grab_set()
        self._hermes_win = win

        tk.Label(win, text="Hermes Agent is not running", bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", SZ_POPUP)).pack(padx=30, pady=(26, 8))
        tk.Label(win, text="This app requires Hermes Agent to be running —\n"
                           "it reads Hermes's live model config and logs.\n"
                           "Open Hermes, then check again.",
                 bg=p["bg"], fg=p["dim"], font=(FONT, SZ_INFO),
                 justify="left").pack(padx=30, pady=(0, 20))

        row = tk.Frame(win, bg=p["bg"])
        row.pack(fill="x", padx=30, pady=(0, 24))
        ttk.Button(row, text="Continue anyway", command=self._dismiss_hermes_gate).pack(
            side="right")
        ttk.Button(row, text="Check again", command=self._retry_hermes).pack(
            side="right", padx=(0, 8))

        win.bind("<Escape>", lambda _e: self._dismiss_hermes_gate())
        self._place_window(win)

    def _retry_hermes(self):
        if not hermes_state.hermes_running():
            self._flash_status("Hermes Agent is still not running")
            return
        self._dismiss_hermes_gate()
        self.after(200, self.refresh)

    def _dismiss_hermes_gate(self):
        win = getattr(self, "_hermes_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._hermes_win = None
        if not self._busy and not self.tree.get_children():
            self.after(200, self.refresh)

    # ---------- window geometry ----------

    def _apply_geometry(self):
        """Reopen where (and how big) the window was last time, else size to screen."""
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        default_w = max(1100, min(int(screen_w * 0.78), 1400))
        default_h = max(640, min(int(screen_h * 0.85), 860))
        match = re.match(r"^(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?$", str(self.ui.get("geometry") or ""))
        if not match:
            self.geometry(f"{default_w}x{default_h}"
                          f"+{(screen_w - default_w) // 2}"
                          f"+{max((screen_h - default_h) // 2, 0)}")
            return
        width = max(960, int(match.group(1)))
        height = max(540, int(match.group(2)))
        pos_x = int(match.group(3)) if match.group(3) else (screen_w - width) // 2
        pos_y = int(match.group(4)) if match.group(4) else max((screen_h - height) // 2, 0)
        # A saved spot on a monitor that no longer exists: center instead.
        if not (0 <= pos_x <= screen_w - 200 and 0 <= pos_y <= screen_h - 120):
            pos_x, pos_y = (screen_w - width) // 2, max((screen_h - height) // 2, 0)
        self.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

    def _on_resize(self, event=None):
        if event is not None and event.widget is not self:
            return
        if self.state() != "normal":
            return
        if self._geom_after_id:
            self.after_cancel(self._geom_after_id)
        self._geom_after_id = self.after(500, self._save_geometry)

    def _save_geometry(self):
        self._geom_after_id = None
        try:
            if self.state() != "normal":
                return
            self.ui["geometry"] = self.geometry()
            save_ui_state(self.ui)
        except Exception:
            pass

    def _on_close(self):
        self._closing = True
        self._save_geometry()
        self.destroy()

    def _safe_after(self, ms, func, *args):
        """Schedule a callback on the UI thread from a worker thread.

        `after` is not thread-safe and raises `RuntimeError` once the mainloop
        has stopped, so a worker that finishes after the window is gone must not
        print a traceback. Drop the callback instead.
        """
        if self._closing:
            return None
        try:
            return self.after(ms, func, *args)
        except (RuntimeError, tk.TclError):
            self._closing = True
            return None

    def _place_window(self, win, width=None, height=None, right=False):
        """Put a fixed-size dialog over this window, clamped on-screen.

        `right=True` right-justifies it (the Additional-info popup sits against
        the window's right edge); otherwise it is centred.
        """
        win.update_idletasks()
        if width is None:
            width = win.winfo_reqwidth()
        if height is None:
            height = win.winfo_reqheight()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = max(1, min(width, screen_w - 20))
        height = max(1, min(height, screen_h - 20))
        if right:
            x = self.winfo_rootx() + self.winfo_width() - width
        else:
            x = self.winfo_rootx() + max((self.winfo_width() - width) // 2, 0)
        y = self.winfo_rooty() + max((self.winfo_height() - height) // 2, 0)
        x = min(max(x, 8), max(screen_w - width - 8, 8))
        y = min(max(y, 8), max(screen_h - height - 8, 8))
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.lift()

    # ---------- theming ----------

    def _c(self, key):
        return self.palette.get(key, theme.FALLBACK_PALETTE[key])

    def _style(self):
        p = self.palette
        style = ttk.Style(self)
        self._cfg_style = style
        style.theme_use("clam")
        style.configure(
            "Treeview", background=p["card"], foreground=p["fg"],
            fieldbackground=p["card"], borderwidth=0, rowheight=38,
            font=(FONT, SZ_TREE),
        )
        style.configure(
            "Treeview.Heading", background=p["head_bg"], foreground=p["head_fg"],
            relief="flat", font=("Segoe UI Semibold", SZ_HEAD), padding=(8, 6),
        )
        # The config table carries its own style so its single-line rows and
        # tag colours never leak into the free tab's Treeview. Rows are a
        # little tighter than the free tab's so the whole chain fits the panel
        # without a vertical scrollbar.
        style.configure(
            "Cfg.Treeview", background=p["card"], foreground=p["fg"],
            fieldbackground=p["card"], borderwidth=0, rowheight=34,
            font=(FONT, SZ_TREE),
        )
        style.configure(
            "Cfg.Treeview.Heading", background=p["head_bg"], foreground=p["head_fg"],
            relief="flat", font=("Segoe UI Semibold", SZ_HEAD), padding=(8, 6),
        )
        style.map(
            "Cfg.Treeview",
            background=[("selected", p["selection"])],
            foreground=[("selected", p["fg"])],
        )
        style.map(
            "Treeview",
            background=[("selected", p["selection"])],
            foreground=[("selected", p["fg"])],
        )
        style.configure("TButton", background=p["head_bg"], foreground=p["fg"], borderwidth=0, padding=12)
        style.map("TButton", background=[("active", p["border"])])
        style.configure("TCheckbutton", background=p["bg"], foreground=p["dim"], font=(FONT, SZ_INFO))
        style.map("TCheckbutton", background=[("active", p["bg"])])
        style.configure("Vertical.TScrollbar", background=p["head_bg"], troughcolor=p["bg"], borderwidth=0)
        style.configure(
            "TCombobox", fieldbackground=p["card"], background=p["head_bg"],
            foreground=p["fg"], arrowcolor=p["fg"],
        )
        style.map("TCombobox", fieldbackground=[("readonly", p["card"])], foreground=[("readonly", p["fg"])])
        style.configure("TNotebook", background=p["bg"], borderwidth=0)
        style.configure("TNotebook.Tab", background=p["head_bg"], foreground=p["dim"], padding=(16, 8))
        style.map(
            "TNotebook.Tab",
            background=[("selected", p["card"])],
            foreground=[("selected", p["fg"])],
        )

    def apply_theme(self, palette, meta=None):
        self.palette = palette
        if meta is not None:
            self.meta = meta
        self.configure(bg=self.palette["bg"])
        self._style()
        self._rebuild()

    def _rebuild(self):
        self._build_ui()
        self._sync_combo()
        for model in self.models:
            self._insert(model)
        self._render_config(self.cfg_rows, self.usage_data,
                            self.trouble_data, self.limits_data)
        self._autofit_columns(self.tree, self.tree_hscroll, self.tree_vscroll)

    def _sync_combo(self):
        label = "Auto (follow Hermes)"
        if self.choice.get("mode") == "skin":
            label = self.choice.get("name", label)
        else:
            followed = theme.desktop_theme_name() or theme._active_name()
            if followed:
                label = f"Auto ({followed})"
        if self.combo_var.get() != label:
            self.combo_var.set(label)

    def _on_skin_select(self, _event=None):
        picked = self.combo_var.get()
        choice = (
            {"mode": "auto"}
            if picked.startswith("Auto")
            else {"mode": "skin", "name": picked}
        )
        if choice == self.choice:
            return
        self.choice = choice
        theme.save_choice(choice)
        self.after(20, self._reload_theme)

    def _reload_theme(self):
        palette, meta = theme.resolve(self.choice)
        self.apply_theme(palette, meta)
        source = self.meta.get("source", "?")
        skin = self.meta.get("skin", "?")
        self._flash_status(f"Theme: {skin} ({'live' if source == 'engine' else source})")

    def _schedule_poll(self):
        if self._poll_id:
            self.after_cancel(self._poll_id)
        self._poll_id = self.after(POLL_MS, self._poll_tick)

    def _poll_tick(self):
        if self.choice.get("mode") == "auto":
            palette, meta = theme.resolve(self.choice)
            if palette != self.palette:
                self.apply_theme(palette, meta)
            self._sync_combo()
        self._schedule_poll()

    # ---------- ui ----------

    def _build_ui(self):
        for widget in list(self.winfo_children()):
            widget.destroy()
        self._build_toolbar()
        # Footer BEFORE the notebook. The packer serves slaves in pack order, so
        # packing the notebook first let its `expand` request take the whole
        # window and push these lines off the bottom edge (the Additional info
        # button ended up at y=0, unmapped, on any window under ~700 px).
        self._build_status()
        self._build_usage_bar()
        self._build_limits_bar()
        self._build_info_bar()
        self._build_notebook()

    def _build_toolbar(self):
        p = self.palette
        bar = tk.Frame(self, bg=p["bg"])
        bar.pack(fill="x", padx=14, pady=(14, 4))
        # The title is the only stretchable column, so a narrow window clips it
        # rather than pushing the buttons off the bar; row 1 (the info line)
        # spans all five columns.
        bar.columnconfigure(0, weight=1)

        tk.Label(bar, text=APP_NAME, bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", SZ_TITLE)).grid(row=0, column=0, sticky="w")
        ttk.Button(bar, text="Refresh", command=self.refresh).grid(
            row=0, column=1, padx=(0, 6), sticky="e")
        self.set_main_btn = ttk.Button(bar, text="Set main model", command=self.set_main_model)
        self.set_main_btn.state(["disabled"])
        self.set_main_btn.grid(row=0, column=2, padx=(0, 6), sticky="e")
        combo = ttk.Combobox(
            bar, textvariable=self.combo_var, values=self.skins,
            state="readonly", width=24,
        )
        combo.bind("<<ComboboxSelected>>", self._on_skin_select)
        combo.grid(row=0, column=3, padx=(0, 6), sticky="e")
        ttk.Button(bar, text="Settings", command=self.open_settings).grid(
            row=0, column=4, sticky="e")

        self.info = tk.Label(bar, text="", bg=p["bg"], fg=p["dim"],
                             font=(FONT, SZ_INFO), anchor="w")
        self.info.grid(row=1, column=0, columnspan=5, sticky="w", pady=(2, 0))

    def _build_notebook(self):
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(4, 2))
        tab_free = tk.Frame(self.nb, bg=self._c("bg"))
        tab_promo = tk.Frame(self.nb, bg=self._c("bg"))
        tab_cfg = tk.Frame(self.nb, bg=self._c("bg"))
        self.nb.add(tab_free, text="Free models")
        self.nb.add(tab_promo, text="Promo models")
        self.nb.add(tab_cfg, text="Hermes config")
        # Switching tabs does not necessarily resize the newly shown tree, so
        # no <Configure> fires and a scrollbar sized for the other tab (or for
        # the previous window size) stays on screen.
        self.nb.bind("<<NotebookTabChanged>>", lambda _e: self._schedule_scroll_sync())
        self._build_catalog_tab(tab_free)
        self._build_promo_tab(tab_promo)
        self._build_config_tab(tab_cfg)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree3.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree2.bind("<<TreeviewSelect>>", self._on_tree_select)

    def _build_info_bar(self):
        p = self.palette
        bar = tk.Frame(self, bg=p["bg"])
        bar.pack(side="bottom", fill="x", padx=14, pady=(2, 0))
        self.info_btn = ttk.Button(bar, text="Additional info",
                                   command=self.open_model_info)
        # Left side: the popup is right-justified to the window edge, so a
        # right-packed button sat underneath it.
        self.info_btn.pack(side="left")
        self.info_btn.state(["disabled"])

    def _build_usage_bar(self):
        # Bottom of the window, outside the tab panel: recent per-model API call
        # counts from logs/agent.log.
        self.usage = tk.Label(
            self, text="Recent API calls: ...", bg=self._c("bg"), fg=self._c("dim"),
            font=(FONT, SZ_INFO), anchor="w",
        )
        self.usage.pack(side="bottom", fill="x", padx=16, pady=(2, 4))

    def _build_limits_bar(self):
        # The account's live ceilings, also below the panel so they read as
        # window-level facts rather than belonging to one tab.
        self.limits = tk.Label(
            self, text="Free-tier limits unknown — hit Refresh",
            bg=self._c("bg"), fg=self._c("accent"), font=(FONT, SZ_INFO), anchor="w",
        )
        self.limits.pack(side="bottom", fill="x", padx=16, pady=(2, 0))

    def _build_catalog_tab(self, parent):
        wrap = tk.Frame(parent, bg=self._c("bg"))
        wrap.pack(fill="both", expand=True, padx=0, pady=(2, 0))

        self.tree = ttk.Treeview(wrap, columns=COLS, show="headings", height=12)
        for col in COLS:
            self.tree.heading(col, text=col, anchor="w")
            self.tree.column(col, width=WIDTHS[col], anchor="w")
        # Scrollbars pack before the tree: the packer serves slaves in order, so
        # a tree packed first with `expand` takes the whole panel and leaves the
        # scrollbars with no strip to occupy.
        self.tree_vscroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree_vscroll.pack(side="right", fill="y")
        self.tree_hscroll = ttk.Scrollbar(wrap, orient="horizontal", command=self.tree.xview)
        self.tree_hscroll.pack(side="bottom", fill="x")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _e: self.copy_selected())
        self.tree.bind("<Button-3>", self._on_free_rclick)
        self.tree.configure(yscrollcommand=self.tree_vscroll.set, xscrollcommand=self.tree_hscroll.set)
        self.tree.bind("<Configure>", self._on_tree_configure, add="+")

    def _build_promo_tab(self, parent):
        p = self.palette
        wrap = tk.Frame(parent, bg=p["bg"])
        wrap.pack(fill="both", expand=True, padx=0, pady=(2, 0))

        self.tree3 = ttk.Treeview(wrap, columns=PROMO_COLS, show="headings", height=12)
        for col in PROMO_COLS:
            self.tree3.heading(col, text=col, anchor="w")
            self.tree3.column(col, width=PROMO_WIDTHS[col], anchor="w")
        # Scrollbars pack before the tree — see _build_catalog_tab.
        self.tree3_vscroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree3.yview)
        self.tree3_vscroll.pack(side="right", fill="y")
        self.tree3_hscroll = ttk.Scrollbar(wrap, orient="horizontal", command=self.tree3.xview)
        self.tree3_hscroll.pack(side="bottom", fill="x")
        self.tree3.pack(side="left", fill="both", expand=True)
        self.tree3.configure(yscrollcommand=self.tree3_vscroll.set,
                             xscrollcommand=self.tree3_hscroll.set)

        self.tree3.tag_configure("temp", foreground=p["warn"])
        self.tree3.tag_configure("promo", foreground=p["accent"])
        # ttk colours a whole row, not a single cell: rows whose leaving date
        # is unknown get the dim text so "none listed" never looks like a date.
        self.tree3.tag_configure("no_expiry", foreground=p["dim"])
        self.tree3.bind("<Double-1>", lambda _e: self.copy_selected())
        self.tree3.bind("<Button-3>", self._on_promo_rclick)
        self.tree3.bind("<Configure>", self._on_promo_configure, add="+")

    def _build_config_tab(self, parent):
        p = self.palette
        wrap = tk.Frame(parent, bg=p["bg"])
        wrap.pack(fill="both", expand=True)

        inner = tk.Frame(wrap, bg=p["bg"])
        inner.pack(fill="both", expand=True)

        self.tree2 = ttk.Treeview(inner, columns=CFG_COLS, show="headings",
                                  height=10, style="Cfg.Treeview")
        for col in CFG_COLS:
            self.tree2.heading(col, text=col, anchor="w")
            self.tree2.column(col, width=CFG_WIDTHS[col], anchor="w")
        # No scrollbars on this tab: the columns are sized to the panel (see
        # _fit_config_columns), so there is nothing to scroll sideways, and the
        # chain is short enough to fit vertically.
        self.tree2_hscroll = None
        self.tree2_vscroll = None
        self.tree2.pack(side="left", fill="both", expand=True)
        self.tree2.bind("<Double-1>", lambda _e: self.copy_row(self.tree2))
        self.tree2.bind("<Button-1>", self._on_cfg_press)
        self.tree2.bind("<B1-Motion>", self._on_cfg_motion)
        self.tree2.bind("<ButtonRelease-1>", self._on_cfg_release)
        self.tree2.bind("<Motion>", self._on_cfg_hover)
        self.tree2.bind("<Button-3>", self._on_cfg_rclick)
        self.tree2.bind("<Configure>", self._on_cfg_configure, add="+")

        self.tree2.tag_configure("free", foreground=p["ok"])
        self.tree2.tag_configure("paid", foreground=p["warn"])
        self.tree2.tag_configure("missing", foreground=p["error"])
        # A preview/alpha/beta slot is amber across the row: ttk colours a whole
        # item, not one cell, and the status stays readable as text.
        self.tree2.tag_configure("temp", foreground=p["warn"])
        self.tree2.tag_configure("dragging", background=p["accent"], foreground=p["fg"])

    def _build_status(self):
        self.status = tk.Label(
            self, text="Connecting…", bg=self._c("bg"), fg=self._c("dim"),
            font=(FONT, SZ_INFO), anchor="w",
        )
        self.status.pack(side="bottom", fill="x", padx=16, pady=(14, 12))

    def _refresh_status(self):
        if not hasattr(self, "status"):
            return
        parts = []
        if self.catalog_meta:
            parts.append(f"{self.catalog_meta.get('free_count')} free models of {self.catalog_meta.get('catalog_rows')} total")
            if self.catalog_meta.get("promo_count") is not None:
                parts.append(f"{self.catalog_meta['promo_count']} promo/preview")
        if hasattr(self, "last_models"):
            parts.append(f"catalog updated {self.last_models}")
        if hasattr(self, "last_deep"):
            parts.append(f"Hermes config checked {self.last_deep}")
        # Also drop the colour a flash set, or a green "copied" line sticks.
        self.status.configure(text="   ·   ".join(parts) or "Connecting…",
                              fg=self._c("dim"))

    def _flash_status(self, message, ms=2600):
        if not hasattr(self, "status"):
            return
        self.status.configure(text=message, fg=self._c("ok"))
        if getattr(self, "_flash_after_id", None):
            self.after_cancel(self._flash_after_id)
        self._flash_after_id = self.after(ms, self._refresh_status)

    # ---------- settings / about ----------

    def _close_popups(self):
        """Only one popup at a time: drop any sheet already open."""
        for attr in ("_info_win", "_settings_win"):
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    if win.winfo_exists():
                        win.destroy()
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)

    def open_settings(self):
        self._close_popups()
        p = self.palette
        win = tk.Toplevel(self)
        self._settings_win = win
        win.title(f"Settings — {APP_NAME}")
        win.configure(bg=p["bg"])
        win.resizable(False, False)
        win.transient(self)
        win.grab_set()

        sec = tk.Label(win, text="Preferences", bg=p["bg"], fg=p["accent"],
                       font=("Segoe UI Semibold", 14), anchor="w")
        sec.pack(fill="x", padx=24, pady=(18, 6))
        prefs = tk.Frame(win, bg=p["bg"])
        prefs.pack(fill="x", padx=28)
        ttk.Checkbutton(prefs, text="Auto models (15 min)", variable=self.auto_models_var,
                        command=self._apply_timers).pack(anchor="w", pady=2)
        ttk.Checkbutton(prefs, text="Deep check (4 h)", variable=self.deep_var,
                        command=self._apply_timers).pack(anchor="w", pady=2)

        sec = tk.Label(win, text="Alert history", bg=p["bg"], fg=p["accent"],
                       font=("Segoe UI Semibold", 14), anchor="w")
        sec.pack(fill="x", padx=24, pady=(14, 6))
        hist = tk.Frame(win, bg=p["border"])
        hist.pack(fill="both", expand=True, padx=24)
        inner = tk.Frame(hist, bg=p["card"])
        inner.pack(fill="both", expand=True)
        text = tk.Text(inner, height=7, bg=p["card"], fg=p["fg"], font=(FONT, 12),
                       relief="flat", wrap="word", padx=8, pady=6)
        text.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(inner, orient="vertical", command=text.yview)
        sb.pack(side="right", fill="y")
        text.configure(yscrollcommand=sb.set)
        for level, color_key in (("critical", "error"), ("warn", "warn"), ("ok", "ok")):
            text.tag_configure(level, foreground=p[color_key])
        entries = list(reversed(self.alert_history[-20:]))
        if not entries:
            text.insert("end", "No alerts yet.\n")
        for entry in entries:
            text.insert("end", f"{entry['ts']}  {entry['text']}\n", entry["level"])
        text.configure(state="disabled")

        sec = tk.Label(win, text="About", bg=p["bg"], fg=p["accent"],
                       font=("Segoe UI Semibold", 14), anchor="w")
        sec.pack(fill="x", padx=24, pady=(14, 6))
        about = tk.Frame(win, bg=p["bg"])
        about.pack(fill="x", padx=28)
        tk.Label(about, text="Created by luxotek", bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", 13)).pack(anchor="w")
        for line in (
            "Checks Hermes's 400+ model list to find which free models are live",
            "right now, so you can set a reliable main model and fallback chain.",
            "Built with AI assistance (Hermes Agent) — see NOTICE.md.",
            "Free for personal use; share and modify with credit + AI notice.",
            "Not for sale by others — luxotek keeps commercial rights. See LICENSE.",
        ):
            tk.Label(about, text=line, bg=p["bg"], fg=p["dim"], font=(FONT, 12),
                     anchor="w", justify="left").pack(fill="x")
        links = tk.Frame(about, bg=p["bg"])
        links.pack(fill="x", pady=(6, 0))
        for label in ("LICENSE", "NOTICE.md"):
            link = tk.Label(links, text=label, bg=p["bg"], fg=p["accent"],
                            font=("Segoe UI Semibold", 12), cursor="hand2")
            link.pack(side="left", padx=(0, 14))
            link.bind("<Button-1>", lambda _e, f=label: self._open_doc(f))

        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(12, 16))
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        width = max(win.winfo_reqwidth(), 540)
        height = min(win.winfo_reqheight(), self.winfo_screenheight() - 80)
        self._place_window(win, width, height)

    def _selected_row(self):
        """Exact row behind the current selection — name alone is ambiguous now
        that the same slug can appear once per promo source."""
        tab = self.nb.index(self.nb.select())
        if tab not in (0, 1):
            return None
        tree, pool = (self.tree, self.models) if tab == 0 else (self.tree3, self.promo_models)
        sel = tree.selection()
        if not sel:
            return None
        values = tree.item(sel[0])["values"]
        source = values[6] if len(values) > 6 else None
        return next((m for m in pool if m.get("name") == values[0]
                     and (tab == 0 or m.get("source") == source)), None)

    def _selected_model(self):
        """(title, info, [(label, value), ...]) for the active tab's selected row."""
        tab = self.nb.index(self.nb.select())
        on_free = tab == 0
        on_promo = tab == 1
        tree = self.tree if on_free else (self.tree3 if on_promo else self.tree2)
        sel = tree.selection()
        if not sel:
            return None
        values = tree.item(sel[0])["values"]
        if on_free or on_promo:
            info = self._selected_row() or {}
            if on_free:
                facts = [("Context", values[1]), ("Inputs", values[2]),
                         ("Output", values[3]), ("Released", values[4]),
                         ("Flags", values[5]), ("Source", values[6])]
            else:
                facts = [("Context", values[1]), ("Inputs", values[2]),
                         ("Output", values[3]), ("Leaves", values[4]),
                         ("Reason", values[5]), ("Source", values[6])]
            return values[0], info, facts
        facts = [("Role", _plain(values[0])), ("Status", _plain(values[2])),
                 ("Last error", _plain(values[3])), ("Calls", _plain(values[4]))]
        return _plain(values[1]), self._model_info(_plain(values[1])), facts

    @staticmethod
    def _source_url(info):
        """Where the model actually lives: HuggingFace, OpenRouter or Nous."""
        extra = (info or {}).get("extra") or {}
        if extra.get("hf"):
            return f"https://huggingface.co/{extra['hf']}", "HuggingFace"
        if extra.get("or_slug"):
            return f"https://openrouter.ai/{extra['or_slug']}", "OpenRouter"
        return "https://portal.nousresearch.com/models", "Nous Portal"

    def _popup_sections(self, on_free, slug, info, facts, on_promo=False):
        """[(label, value, palette key)] for the popup's labelled sections.

        The config tab keeps only the verdict and the error on the table, so
        everything it dropped lands here — lifecycle, failover, provider.
        """
        fact_map = dict(facts)
        if on_free or on_promo:
            keys = (("Context", "Inputs", "Output", "Released", "Flags", "Source")
                    if on_free else
                    ("Context", "Inputs", "Output", "Leaves", "Reason", "Source"))
            return [
                (key, fact_map.get(key, "None"),
                 "warn" if key == "Leaves" and fact_map.get(key) == NO_EXPIRY_TEXT
                 else "fg")
                for key in keys
            ]
        status = fact_map.get("Status", "")
        temp = self._temp_text(info)
        pool = list(self.models) + list(self.promo_models)
        row = next((m for m in pool if m.get("name") == slug), None)
        src = row or info or {}
        route = src.get("route") or (info or {}).get("route")
        return [
            ("Verdict", status or "None",
             "ok" if "FREE" in status else "warn" if "PAID" in status else "error"),
            ("Lifecycle", temp if temp != "-" else "None",
             "warn" if info.get("temp") else "fg"),
            ("Failover", self._fallback_text(slug, self.trouble_data), "accent"),
            ("Recent calls", fact_map.get("Calls", "None"), "fg"),
            ("Source", src.get("source") or "None", "fg"),
            ("Provider", hermes_state.provider_for_route(route) or "None", "fg"),
        ]

    def _section_grid(self, parent, sections, width):
        """Label-above-value sections in three columns, like the mockup."""
        per_row = 3
        cell_w = max((width - 44 - 2 * 14) // per_row, 120)
        p = self.palette
        grid = tk.Frame(parent, bg=p["bg"])
        grid.pack(fill="x", pady=(10, 0))
        for col in range(per_row):
            grid.columnconfigure(col, weight=1, uniform="sec")
        for index, (label, value, color_key) in enumerate(sections):
            row, col = divmod(index, per_row)
            cell = tk.Frame(grid, bg=p["bg"])
            cell.grid(row=row, column=col, sticky="nw", padx=(0, 14), pady=(0, 8))
            tk.Label(cell, text=label.upper(), bg=p["bg"], fg=p["dim"],
                     font=("Segoe UI Semibold", SZ_POPUP_META - 2),
                     anchor="w").pack(anchor="w")
            tk.Label(cell, text=value, bg=p["bg"], fg=p[color_key],
                     font=(FONT, SZ_POPUP - 1), anchor="w", justify="left",
                     wraplength=cell_w).pack(anchor="w")

    def open_model_info(self):
        """Popup sheet for the selected row — everything the panel used to squeeze in."""
        self._close_popups()
        p = self.palette
        picked = self._selected_model()
        if picked is None:
            return
        title, info, facts = picked
        on_free = self.nb.index(self.nb.select()) == 0
        on_promo = self.nb.index(self.nb.select()) == 1
        chips, body, scores = self._model_detail(info, lifecycle=on_free or on_promo)

        win = tk.Toplevel(self)
        win.title(f"Additional info — {title}")
        win.configure(bg=p["bg"])
        win.resizable(False, False)
        win.transient(self)
        self._info_win = win

        width = max(min(self.winfo_width() - 48, 760), 520)
        wrap = width - 44

        head = tk.Frame(win, bg=p["bg"])
        head.pack(fill="x", padx=22, pady=(16, 4))
        tk.Label(head, text=f"Additional info — {title}", bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", SZ_POPUP + 1), anchor="w", justify="left",
                 wraplength=wrap).pack(fill="x")
        self._section_grid(head, self._popup_sections(
            on_free, title, info, facts, on_promo), width)
        tk.Label(head, text=chips, bg=p["bg"], fg=p["accent"], font=(FONT, SZ_POPUP_META),
                 anchor="w", justify="left", wraplength=wrap).pack(fill="x", pady=(2, 0))
        url, host = self._source_url(info)
        link = tk.Label(head, text=f"Full description on {host} →",
                        bg=p["bg"], fg=p["accent"], cursor="hand2", anchor="w",
                        font=("Segoe UI Semibold", SZ_POPUP_META, "underline"),
                        justify="left", wraplength=wrap)
        link.pack(fill="x", pady=(4, 0))
        link.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))

        # Close packs BEFORE the scrollable body. The packer serves slaves in
        # order, so a button packed after an `expand` slave is served last: once
        # the window is shorter than its content it gets squeezed to zero, which
        # is exactly how the button disappeared.
        foot = tk.Frame(win, bg=p["bg"])
        foot.pack(side="bottom", fill="x", padx=22, pady=(8, 14))
        close_btn = ttk.Button(foot, text="Close", command=win.destroy)
        close_btn.pack(side="right")

        box = tk.Frame(win, bg=p["border"])
        box.pack(fill="both", expand=True, padx=22)
        inner = tk.Frame(box, bg=p["card"])
        inner.pack(fill="both", expand=True)
        text = tk.Text(inner, height=12, bg=p["card"], fg=p["fg"], font=(FONT, SZ_POPUP),
                       relief="flat", wrap="word", padx=10, pady=8)
        text.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(inner, orient="vertical", command=text.yview)
        sb.pack(side="right", fill="y")
        text.configure(yscrollcommand=sb.set)
        text.insert("end", body + "\n")
        if scores:
            text.insert("end", "\n" + scores + "\n")
        text.configure(state="disabled")

        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Destroy>", lambda _e: setattr(self, "_info_win", None))

        win.update_idletasks()
        screen_cap = self.winfo_screenheight() - 100
        width = min(width, self.winfo_screenwidth() - 20)
        # Size to the content, but never so short that the header squeezes the
        # description into unreadability (it scrolls instead), and never taller
        # than the screen. The window is fixed-size, so this is the whole
        # contract: everything below the header lives in the scrolling area.
        height = min(max(win.winfo_reqheight(), head.winfo_reqheight() + 200),
                     head.winfo_reqheight() + 260, screen_cap)
        self._place_window(win, width, height, right=True)

    def _open_doc(self, filename):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
        try:
            os.startfile(path)
        except Exception:
            webbrowser.open("https://github.com/luxotek/Hermes-Free-Model-Monitor")

    # ---------- column fitting ----------

    def _autofit_columns(self, tree, hscroll, vscroll=None):
        """Size each column to its own widest cell; scroll rather than wrap."""
        font = self._measure_font
        for index, col in enumerate(tree["columns"]):
            width = font.measure(str(tree.heading(col)["text"])) + 24
            for item in tree.get_children():
                values = tree.item(item)["values"]
                if index < len(values):
                    width = max(width, font.measure(str(values[index])) + 24)
            tree.column(col, width=min(max(width, 64), 460 if col == "Model" else 300),
                        stretch=False)
        tree.update_idletasks()
        self._sync_hscroll(tree, hscroll)
        if vscroll is not None:
            self._sync_vscroll(tree, vscroll)

    @staticmethod
    def _shown(widget):
        """Is this widget actually packed? `winfo_ismapped` is not the test.

        A scrollbar inside an unselected notebook tab is unpacked-or-not but
        *unmapped* either way, so `winfo_ismapped` reads False for a scrollbar
        that is correctly showing and the sync then "fixes" it wrongly.
        """
        try:
            return widget.winfo_manager() == "pack"
        except Exception:  # noqa: BLE001
            return False

    def _sync_vscroll(self, tree, vscroll):
        if tree is None or vscroll is None:
            return
        try:
            if not tree.winfo_exists() or not tree.winfo_ismapped():
                return
        except Exception:
            return
        tree.update_idletasks()
        first, last = tree.yview()
        need = last - first < 0.999
        if need == self._shown(vscroll):
            return
        if need:
            vscroll.pack(side="right", fill="y", before=tree)
        else:
            vscroll.pack_forget()

    def _fit_config_columns(self):
        """Size the config columns to the panel, so the tab never scrolls.

        Content-sized when they fit, proportionally squeezed when they do not:
        the table always spans exactly the panel instead of overflowing it.
        """
        tree = self.tree2
        avail = tree.winfo_width() - 2
        if avail <= 1:
            return  # not laid out yet; <Configure> re-fits
        font = self._measure_font
        widths = []
        for index, col in enumerate(tree["columns"]):
            width = font.measure(str(tree.heading(col)["text"])) + 24
            for item in tree.get_children():
                values = tree.item(item)["values"]
                if index < len(values):
                    width = max(width, font.measure(str(values[index])) + 24)
            widths.append(max(width, 64))
        total = sum(widths)
        if total > avail:
            widths = [max(int(round(w * avail / total)), 40) for w in widths]
        for col, width in zip(tree["columns"], widths):
            tree.column(col, width=width, stretch=False)
        tree.update_idletasks()

    def _on_cfg_configure(self, _event=None):
        """Re-fit after a resize; the immediate pass can see a stale width."""
        self._fit_config_columns()
        if self._cfg_fit_after_id:
            self.after_cancel(self._cfg_fit_after_id)
        self._cfg_fit_after_id = self.after(120, self._fit_config_columns)

    def _on_tree_configure(self, event):
        """Scrollbars follow the panel; re-checked once layout has settled."""
        self._sync_vscroll(self.tree, self.tree_vscroll)
        self._sync_hscroll(self.tree, self.tree_hscroll)
        self._schedule_scroll_sync()

    def _on_promo_configure(self, _event=None):
        self._sync_vscroll(self.tree3, self.tree3_vscroll)
        self._sync_hscroll(self.tree3, self.tree3_hscroll)
        self._schedule_scroll_sync()

    def _schedule_scroll_sync(self):
        """Re-run the scrollbar check after the resize has settled.

        `<Configure>` can arrive while the tree still reports its previous
        width, which leaves the horizontal scrollbar showing the old answer.
        """
        if self._scroll_sync_after_id:
            self.after_cancel(self._scroll_sync_after_id)
        self._scroll_sync_after_id = self.after(120, self._scroll_sync)

    def _scroll_sync(self):
        self._scroll_sync_after_id = None
        try:
            for tree, hs, vs in ((self.tree, self.tree_hscroll, self.tree_vscroll),
                                 (self.tree3, self.tree3_hscroll, self.tree3_vscroll),
                                 (self.tree2, self.tree2_hscroll, self.tree2_vscroll)):
                self._sync_vscroll(tree, vs)
                self._sync_hscroll(tree, hs)
        except tk.TclError:
            pass

    def _sync_hscroll(self, tree, hscroll):
        """Show the horizontal scrollbar only when the columns overflow."""
        if tree is None or hscroll is None:
            return
        try:
            if not tree.winfo_exists() or not tree.winfo_ismapped():
                return
        except Exception:
            return
        viewport = tree.winfo_width() - 4
        if viewport <= 1:
            return  # not laid out yet; <Configure> re-syncs
        need = sum(tree.column(col, "width") for col in tree["columns"]) > viewport
        if need == self._shown(hscroll):
            return
        if need:
            # `before` keeps the scrollbar ahead of the tree in pack order; when
            # the tree is served first its `expand` takes the whole panel and
            # the re-packed scrollbar gets no strip at all.
            hscroll.pack(side="bottom", fill="x", before=tree)
        else:
            hscroll.pack_forget()

    # ---------- empty states / bubbles ----------

    def _empty_overlay(self, key, parent, title, lines):
        self._clear_empty(key)
        p = self.palette
        frame = tk.Frame(parent, bg=p["bg"])
        tk.Label(frame, text=title, bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", 15)).pack(pady=(0, 4))
        for line in lines:
            tk.Label(frame, text=line, bg=p["bg"], fg=p["dim"],
                     font=(FONT, SZ_INFO)).pack()
        frame.place(in_=parent, relx=0.5, rely=0.5, anchor="center")
        self._empty_frames[key] = frame

    def _clear_empty(self, key):
        frame = self._empty_frames.pop(key, None)
        if frame is not None:
            try:
                frame.destroy()
            except Exception:
                pass

    def _record_history(self, level, text):
        ts = datetime.datetime.now().strftime("%H:%M")
        self.alert_history.append({"ts": ts, "level": level, "text": text})
        self.alert_history = self.alert_history[-20:]

    def _notify(self, title, message, level="info"):
        if self.bubbles is not None:
            self.bubbles.show(title, message, level)

    # ---------- data ----------

    def refresh(self):
        self._fetch(models=True, deep=True)

    def refresh_models(self):
        self._fetch(models=True, deep=False)

    def refresh_deep(self):
        self._fetch(models=False, deep=True)

    def _fetch(self, models=True, deep=True):
        if self._busy:
            return
        self._busy = True
        self.status.configure(text="Checking...", fg=self._c("dim"))

        def work():
            models_out = None
            meta_out = None
            promos_out = []
            hf_meta_out = {}
            cfg_rows = []
            usage = None
            fb_entries = []
            trouble = {}
            if models:
                try:
                    models_out, meta_out = nous_core.fetch_free_models(permanent_only=False)
                except Exception as exc:  # noqa: BLE001
                    # Bind it: Python clears `exc` when the except block ends, so a
                    # bare closure over it raises NameError inside the callback.
                    self._safe_after(0, lambda e=exc: self._show_error(e))
                    return
                try:
                    promos_out, hf_meta_out = hf_core.fetch_promos()
                except Exception as exc:  # noqa: BLE001
                    # A failed HF read must not cost us the other two sources.
                    hf_meta_out = {"error": str(exc)}
            if deep:
                try:
                    cfg_rows = hermes_state.configured_models()
                    usage = hermes_state.recent_usage()
                except Exception:
                    cfg_rows, usage = [], {"counts": {}, "fallbacks": [], "last": None}
                try:
                    fb_entries = hermes_state.fallback_chain()
                except Exception:
                    fb_entries = []
                try:
                    trouble = hermes_state.troubleshooting()
                except Exception:
                    trouble = {}
            # Paint first, then spend the slow network calls on the limits line.
            # The rate-limit probe is a live completion (~4 s) and the
            # OpenRouter pool another request; neither should hold the panels.
            self._safe_after(0, lambda m=models_out, mt=meta_out, cr=cfg_rows,
                             u=usage, fb=fb_entries, tr=trouble, po=promos_out,
                             hm=hf_meta_out: self._show(
                                 m, mt, cr, u, fb, tr, promos=po, hf_meta=hm))
            if deep:
                try:
                    limits = self._probe_limits(cfg_rows)
                except Exception:
                    limits = {}
                self._safe_after(0, lambda: self._render_limits(limits))

        threading.Thread(target=work, daemon=True).start()

    def _probe_limits(self, cfg_rows):
        """The account's live ceilings: a probe for the Nous bucket, plus the
        OpenRouter pool. One tiny completion; a 429 still answers."""
        limits = {}
        main = next((r["model"] for r in cfg_rows if r["role"].startswith("main")), None)
        if main:
            try:
                limits["probe"] = hermes_state.probe_rate_limit(main)
            except Exception as exc:  # noqa: BLE001
                limits["probe"] = {"error": str(exc)}
        try:
            limits["openrouter"] = nous_core.openrouter_pool()
        except Exception:
            limits["openrouter"] = None
        return limits

    def _classify(self, slug, free_names, catalog_ids):
        if slug in free_names:
            return "free", "in live free list"
        base = slug.split(":", 1)[0]
        if slug in catalog_ids or base in catalog_ids:
            return "paid", "listed, not free"
        return "missing", "not in catalog (dead?)"

    def _model_info(self, slug):
        """Context/flags for a configured model: catalog entry, else free row."""
        info = self.catalog_lookup.get(slug)
        if info is None and slug.endswith(":free"):
            info = self.catalog_lookup.get(slug[: -len(":free")])
        if info is None:
            for model in list(self.models) + list(self.promo_models):
                if model["name"] == slug:
                    return model
        return info or {}

    @staticmethod
    def _temp_text(info):
        """Lifecycle column: the marker is the alarm, so it leads."""
        temp = info.get("temp") or ""
        end = info.get("end") or ""
        if temp and end:
            return f"{temp.upper()} · ends {end}"
        if temp:
            return temp.upper()
        if end:
            return f"ends {end}"
        return "-"

    @staticmethod
    def _expires_text(info):
        """Leaving date for the promo column; a word, never a blank or dash."""
        end = str((info or {}).get("end") or "").strip()
        return end if end else NO_EXPIRY_TEXT

    @staticmethod
    def _promo_reason(info):
        extra = (info or {}).get("extra") or {}
        if extra.get("reason"):
            return str(extra["reason"])
        temp = str((info or {}).get("temp") or "").strip()
        if temp:
            return temp.upper()
        return "expiring" if (info or {}).get("end") else "-"

    @staticmethod
    def _stamp_text(stamp):
        """`2026-11-16 18:24:38` -> `11/16/2026 18:24`; '' when unreadable.

        The time of day is part of the stamp on purpose: a `retry 3h36m` delay
        is meaningless without knowing when it started.
        """
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", str(stamp or ""))
        if not match:
            return ""
        return (f"{match.group(2)}/{match.group(3)}/{match.group(1)} "
                f"{match.group(4)}:{match.group(5)}")

    @staticmethod
    def _last_error_text(slug, trouble):
        """`11/16/2026 18:24 · 429 rate limit ×43 · retry 2s`, or `No error`.

        When first, then what, then the delay: the timestamp is what makes a
        bare `404 gone ×3` mean something, and the time of day is what makes
        the retry delay interpretable.
        """
        rec = (trouble or {}).get("errors", {}).get(slug)
        if not rec:
            return "No error"
        stamp = App._stamp_text(rec.get("last"))
        text = f"{rec.get('label', 'error')} ×{rec.get('count', 1)}"
        if rec.get("label", "").startswith("429"):
            asked = (trouble or {}).get("retry", {}).get(slug)
            wait = hermes_state._duration(asked)
            if wait:
                text += f" · retry {wait}"
        return f"{stamp} · {text}" if stamp else text

    @staticmethod
    def _fallback_text(slug, trouble):
        """`→ stepfun/step-3.7-flash:free ×3` (failed over to) / `← …` (caught one)."""
        rec = (trouble or {}).get("fallbacks", {}).get(slug)
        if not rec:
            return "None"
        return f"{rec['dir']} {rec['other']} ×{rec['count']}"

    @staticmethod
    def _calls_text(slug, trouble):
        return str((trouble or {}).get("calls", {}).get(slug, 0))

    @staticmethod
    def _model_detail(info, extra_bits=None, lifecycle=False):
        """Facts for the detail panel that are not already columns."""
        extra = (info or {}).get("extra") or {}
        bits = list(extra_bits or [])
        if extra.get("moderated") is True:
            bits.append("moderated")
        reasoning = extra.get("reasoning")
        if reasoning:
            bits.append({"mandatory": "reasoning mandatory",
                          "default-on": "reasoning default-on"}.get(
                              reasoning, "reasoning optional"))
        if extra.get("synthesized"):
            bits.append("synthesized free tier")
        if extra.get("cutoff"):
            bits.append(f"cutoff {extra['cutoff']}")
        if extra.get("hf"):
            bits.append(f"hf {extra['hf']}")
        if lifecycle:
            marker = App._temp_text(info)
            if marker != "-":
                bits.append(marker)
        chips = "   ·   ".join(bits) or "No extra flags reported"

        body = extra.get("description") or "No description reported."

        analysis = extra.get("aa") or {}
        scores = "   ·   ".join(
            f"{key.replace('_index', '')} {analysis[key]}"
            for key in ("intelligence_index", "coding_index", "agentic_index")
            if analysis.get(key) is not None
        )
        return chips, body, (f"AA   {scores}" if scores else "")

    @staticmethod
    def _released_text(info):
        """Release date from the catalog's `created` timestamp."""
        ts = info.get("created")
        if not ts:
            return "-"
        try:
            return datetime.datetime.fromtimestamp(int(ts), datetime.UTC).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            return "-"

    def _insert(self, model):
        flags = []
        if model["vision"]:
            flags.append("vision")
        if model["video"]:
            flags.append("video")
        if model["compaction"]:
            flags.append("compaction")
        ctx = model["context"]
        out = model.get("output")
        self.tree.insert(
            "", "end",
            values=(
                model["name"],
                f"{ctx:,}" if ctx else "?",
                model["inputs"],
                f"{out:,}" if out else "?",
                self._released_text(model),
                ", ".join(flags) or "-",
                model["source"],
            ),
        )

    def _insert_promo(self, model):
        ctx = model.get("context")
        out = model.get("output")
        if not model.get("end"):
            tag = "no_expiry"
        elif model.get("temp"):
            tag = "temp"
        else:
            tag = "promo"
        self.tree3.insert(
            "", "end",
            values=(
                model["name"],
                f"{ctx:,}" if ctx else "?",
                model["inputs"],
                f"{out:,}" if out else "?",
                self._expires_text(model),
                self._promo_reason(model),
                model["source"],
            ),
            tags=(tag,),
        )

    def _render_config(self, rows, usage, trouble=None, limits=None):
        trouble = trouble or {}
        self.cfg_rows = rows
        self.usage_data = usage
        self.trouble_data = trouble
        self.limits_data = limits or {}
        if not hasattr(self, "tree2"):
            return
        self.tree2.delete(*self.tree2.get_children())
        free_names = {m["name"] for m in self.models}
        catalog_ids = set(self.catalog_meta.get("catalog_ids", []))
        for row in rows:
            status, detail = self._classify(row["model"], free_names, catalog_ids)
            info = self._model_info(row["model"])
            slug = row["model"]
            tags = [status]
            if info.get("temp"):
                tags.append("temp")
            values = (
                row["role"], slug, f"{status.upper()} · {detail}",
                self._last_error_text(slug, trouble),
                self._calls_text(slug, trouble),
            )
            self.tree2.insert("", "end", values=values, tags=tuple(tags))

        # Fallback rows only: remember which tree row is which fallback_providers slot
        # so they can be dragged into a new order and removed by right-click.
        self._fb_rows = []
        self._fb_chain = {}
        for item in self.tree2.get_children():
            role = _plain(self.tree2.item(item)["values"][0])
            if role.startswith("fallback #"):
                try:
                    self._fb_chain[item] = int(role.split("#", 1)[1]) - 1
                except ValueError:
                    continue
                self._fb_rows.append(item)

        counts = usage.get("counts", {})
        top = ", ".join(f"{k} ×{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:4])
        text = f"Recent API calls: {top or 'none'}"
        if usage.get("last"):
            text += f" · last: {usage['last']}"
        fallbacks = usage.get("fallbacks") or []
        if fallbacks:
            text += f" · fallbacks fired: {len(fallbacks)}"
        self.usage.configure(text=text)

        self._render_limits(limits)

        if rows:
            self._clear_empty("config")
        elif getattr(self, "_data_loaded", False) and hasattr(self, "tree2"):
            self._empty_overlay(
                "config", self.tree2.master,
                "No configured models found",
                ["Nothing returned for model.default, auxiliary pins, or fallbacks.",
                 "Tip: anything pinned here is classified FREE / PAID / MISSING."],
            )
        self._fit_config_columns()

    def _render_limits(self, limits):
        """The account's live ceilings: Nous fair-share bucket + OpenRouter pool."""
        if not hasattr(self, "limits") or limits is None:
            return  # not fetched yet on this pass; keep the previous reading
        parts = []
        probe = (limits or {}).get("probe") or {}
        if probe.get("remaining") is not None and probe.get("limit"):
            reset = probe.get("reset")
            tail = f" · resets in {hermes_state._duration(reset)}" if reset else ""
            parts.append(
                f"Nous free tier: {probe['remaining']}/{probe['limit']} requests{tail}"
            )
        pool = (limits or {}).get("openrouter")
        if pool and pool.get("limit"):
            parts.append(
                f"OpenRouter free pool: {pool.get('remaining')}/{pool['limit']} today"
            )
        self.limits.configure(text="   ·   ".join(parts) or "Free-tier limits unknown — hit Refresh")

    def _show(self, models, meta, cfg_rows, usage, fb_entries=None, trouble=None,
              limits=None, promos=None, hf_meta=None):
        self._busy = False
        if fb_entries is not None:
            self.fallback_entries = fb_entries
        stamp = datetime.datetime.now().strftime("%H:%M")
        if models is not None:
            permanent = [r for r in models if not r.get("temp") and not r.get("end")]
            temp_rows = [r for r in models if r.get("temp") or r.get("end")]
            self.models = permanent
            # Keep every source's row: an HF promo and an OpenRouter promo for
            # the same slug can have different reach and different lifetimes.
            # The Source/Reason columns are what tell them apart.
            self.promo_models = temp_rows + list(promos or [])
            self.hf_meta = hf_meta or {}
            if meta is not None:
                meta["free_count"] = len(permanent)
                meta["promo_count"] = len(self.promo_models)
            self.catalog_meta = meta
            self.catalog_lookup = (meta or {}).get("catalog_lookup", {})
            if hasattr(self, "tree"):
                self.tree.delete(*self.tree.get_children())
                for model in permanent:
                    self._insert(model)
                if permanent:
                    self._clear_empty("models")
                else:
                    self._empty_overlay(
                        "models", self.tree.master,
                        "No free models right now",
                        ["The Portal + inference union came back empty.",
                         "Tip: check your login with `hermes setup`, then hit Refresh."],
                    )
                self._autofit_columns(self.tree, self.tree_hscroll, self.tree_vscroll)
            if hasattr(self, "tree3"):
                self.tree3.delete(*self.tree3.get_children())
                for model in self.promo_models:
                    self._insert_promo(model)
                if self.promo_models:
                    self._clear_empty("promo")
                else:
                    lines = [
                        "No preview, promo or expiring rows came back from the three sources.",
                        "Hugging Face: no promos or preview/alpha/beta/exp models listed.",
                    ]
                    if self.hf_meta.get("error"):
                        lines.append(f"HF read failed: {self.hf_meta['error']}")
                    self._empty_overlay(
                        "promo", self.tree3.master,
                        "No promo models right now", lines,
                    )
                self._autofit_columns(self.tree3, self.tree3_hscroll, self.tree3_vscroll)
            self.last_models = stamp
        if usage is not None:
            self._render_config(cfg_rows, usage, trouble, limits)
            self._data_loaded = True
            self.last_deep = stamp
            self._evaluate_alerts(cfg_rows, usage, stamp)
            self._evaluate_active_alert(usage)
            self._evaluate_fallback_alerts(usage)

        self._refresh_status()
        self._render_account(cfg_rows)

    def _render_account(self, cfg_rows):
        """Toolbar line: which provider actually serves the pinned main model.

        Route first (the APIs' own answer), then Hermes's configured provider.
        No constant — blank when neither says.
        """
        main = next((r["model"] for r in (cfg_rows or [])
                     if r["role"].startswith("main")), None)
        provider = None
        if main:
            row = next((m for m in self.models if m.get("name") == main), None)
            provider = hermes_state.provider_for_route((row or {}).get("route"))
        if not provider:
            provider = next((r.get("provider") for r in (cfg_rows or [])
                             if r["role"].startswith("main") and r.get("provider")), "")
        self.info.configure(text=f"account: {provider}" if provider else "")

    def _evaluate_alerts(self, cfg_rows, usage, stamp):
        free_names = {m["name"] for m in self.models}
        catalog_ids = set(self.catalog_meta.get("catalog_ids", []))
        new_alerts, current = alerts.compute_alerts(
            self.ui.get("statuses", {}), cfg_rows, free_names, catalog_ids
        )
        if new_alerts:
            self.ui["statuses"] = current
            save_ui_state(self.ui)
            alerts.flash_taskbar(self)
            for alert in new_alerts:
                self._record_history(alert["level"], alert["text"])
                self._notify("Model alert", alert["text"], alert["level"])

    def _evaluate_active_alert(self, usage):
        last = usage.get("last")
        if not last:
            self._last_alerted_active = None
            return
        if last not in self.models and last not in self.catalog_meta.get("catalog_ids", []):
            if last != self._last_alerted_active:
                text = f"Active model {last} is no longer available"
                self._record_history("critical", text)
                self._notify("Active model gone", text, "critical")
                self._last_alerted_active = last

    def _evaluate_fallback_alerts(self, usage):
        """A fallback firing is the one event you act on: the model you were
        using just failed over.

        `recent_usage` scans a log window, so the same line comes back on every
        refresh; count occurrences per source→target pair and alert only on the
        growth, so a repeat failure alerts again and one refresh does not.
        """
        current = {}
        for entry in (usage or {}).get("fallbacks") or []:
            src, dst = entry[0], entry[1]
            current[(src, dst)] = current.get((src, dst), 0) + 1
        known = self._fallback_counts
        if known is None:
            # First deep check: record what the log already holds rather than
            # bursting a bubble for every fallback that came before it.
            self._fallback_counts = current
            return
        for (src, dst), count in current.items():
            if count <= known.get((src, dst), 0):
                continue
            known[(src, dst)] = count
            text = f"{src} → {dst}"
            reason = self._fallback_reason(src)
            if reason:
                text += f" — {reason}"
            self._record_history("warn", f"Fallback: {text}")
            self._notify("Fallback fired", text, "warn")
        # A pair that has scrolled out of the window is forgotten, so the next
        # occurrence alerts again rather than being read as the same old one.
        for key in [k for k in known if k not in current]:
            del known[key]

    def _fallback_reason(self, slug):
        """The last failure recorded for the model that fell back, if any."""
        rec = (self.trouble_data or {}).get("errors", {}).get(slug)
        label = (rec or {}).get("label")
        return f"{label} ×{rec.get('count', 1)}" if label else ""

    def _on_tree_select(self, event=None):
        tree = getattr(event, "widget", None) or getattr(self, "tree", None)
        if tree is None:
            return
        try:
            if not tree.winfo_exists():
                return
        except Exception:
            return
        sel = tree.selection()
        if not sel:
            return
        values = tree.item(sel[0])["values"]
        self.selected_slug = (_plain(values[1]).replace(" ", "")
                              if tree is self.tree2 else values[0])
        if self.set_main_btn is not None:
            self.set_main_btn.state(["!disabled"])
        if getattr(self, "info_btn", None) is not None:
            self.info_btn.state(["!disabled"])

    def _show_error(self, error):
        self._busy = False
        if getattr(self, "_flash_after_id", None):
            self.after_cancel(self._flash_after_id)
        self.status.configure(text=f"Error: {error}", fg=self._c("error"))
        self.info.configure(text="")
        self._notify("Refresh failed", str(error)[:160], "critical")

    def _show_openrouter_help(self, slug):
        """Dark sheet explaining how to get an OpenRouter key into Hermes.

        The list is free to read, so the models stay listed without a token —
        but calling one needs the user's own key, and this is where they get it.
        """
        p = self.palette
        win = tk.Toplevel(self)
        win.title("OpenRouter token needed")
        win.configure(bg=p["bg"])
        win.resizable(False, False)
        win.transient(self)

        tk.Label(win, text="OpenRouter token needed", bg=p["bg"], fg=p["fg"],
                 font=("Segoe UI Semibold", SZ_POPUP)).pack(padx=32, pady=(26, 8))
        tk.Label(win, text=f"{slug} is served by OpenRouter. Listing it is free,\n"
                           "but calling it needs your own OpenRouter API key\n"
                           "in Hermes — HFMM never sees or stores it.",
                 bg=p["bg"], fg=p["dim"], font=(FONT, SZ_INFO),
                 justify="left").pack(padx=32, pady=(0, 16))

        def link(text, url, y):
            lb = tk.Label(win, text=text, bg=p["bg"], fg=p["accent"],
                          font=(FONT, SZ_INFO, "underline"), cursor="hand2")
            lb.pack(anchor="w", padx=32, pady=y)
            lb.bind("<Button-1>", lambda _e: webbrowser.open(url))

        def step(text, y):
            tk.Label(win, text=text, bg=p["bg"], fg=p["fg"],
                     font=(FONT, SZ_INFO)).pack(anchor="w", padx=32, pady=y)

        step("1.  Create a free OpenRouter account", (0,))
        link("      " + OPENROUTER_SIGNUP_URL, OPENROUTER_SIGNUP_URL, (0,))
        step("2.  Make an API key", (10,))
        link("      " + OPENROUTER_KEYS_URL, OPENROUTER_KEYS_URL, (0,))
        step("3.  Add it to Hermes's .env — the file Hermes loads:", (10,))
        env_path = os.path.join(nous_core.hermes_home() or
                                os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes"),
                                ".env")
        tk.Label(win, text=f"      OPENROUTER_API_KEY=sk-or-…\n      {env_path}",
                 bg=p["bg"], fg=p["dim"], font=(FONT, SZ_POPUP_META),
                 justify="left").pack(anchor="w", padx=32, pady=(0, 14))
        tk.Label(win, text="Then hit Refresh — the models stay listed either way.",
                 bg=p["bg"], fg=p["dim"], font=(FONT, SZ_INFO)).pack(anchor="w", padx=32)

        row = tk.Frame(win, bg=p["bg"])
        row.pack(fill="x", padx=32, pady=(20, 24))
        ttk.Button(row, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(row, text="Open sign-up page",
                   command=lambda: webbrowser.open(OPENROUTER_SIGNUP_URL)).pack(
            side="right", padx=(0, 8))

        win.bind("<Escape>", lambda _e: win.destroy())
        self._place_window(win)

    def set_main_model(self):
        slug = self.selected_slug
        if not slug:
            return
        row = self._selected_row() or next(
            (m for m in list(self.models) + list(self.promo_models)
             if m.get("name") == slug), None)
        if row is None:
            messagebox.showwarning(
                "No model selected", f"{slug} isn't on the live model lists.\nPick a model in the Free or Promo models table."
            )
            return
        if (row and row.get("route") == "openrouter"
                and not nous_core.openrouter_key()):
            self._flash_status(f"OpenRouter token needed for {slug}")
            self._show_openrouter_help(slug)
            return
        promo_names = {m["name"] for m in self.promo_models}
        note = ("\n\nNOTE: this is a preview/promo — it can expire or change."
                if slug in promo_names else "")
        if not messagebox.askyesno(
            "Set main model",
            f"Set Hermes main model to:\n\n{slug}\n\nHermes picks it up from the next turn.\n\nFor this chat only: /model {slug}{note}",
        ):
            return
        try:
            proc = hermes_state.run_hermes(["config", "set", "model.default", slug], timeout=30)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Set main model failed", str(exc))
            self._flash_status("Set main model failed")
            return
        if proc.returncode == 0:
            self._flash_status(f"Main model set to {slug}")
            self.refresh_deep()
        else:
            messagebox.showerror("Set main model failed", (proc.stderr or proc.stdout or "unknown error").strip())
            self._flash_status("Set main model failed")

    def _copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        self._flash_status("Copied: " + text)

    def copy_selected(self):
        tab = self.nb.index(self.nb.select())
        tree = self.tree if tab == 0 else (self.tree3 if tab == 1 else self.tree2)
        if not tree.selection():
            return
        index = 1 if tree is self.tree2 else 0
        self._copy(_plain(tree.item(tree.selection()[0])["values"][index]))

    def copy_row(self, tree):
        if not tree.selection():
            return
        self._copy(_plain(tree.item(tree.selection()[0])["values"][1]))

    # ---------- fallback chain editing ----------

    def _on_free_rclick(self, event):
        """Right-click selects the row under the pointer, then opens the context menu."""
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        self.tree.focus_set()
        self.selected_slug = self.tree.item(row)["values"][0]
        self._popup_free_menu(event)

    def _on_promo_rclick(self, event):
        row = self.tree3.identify_row(event.y)
        if not row:
            return
        self.tree3.selection_set(row)
        self.tree3.focus_set()
        self.selected_slug = self.tree3.item(row)["values"][0]
        self._popup_free_menu(event)

    def _menu(self, parent=None):
        return tk.Menu(
            parent or self, tearoff=0,
            bg=self._c("card"), fg=self._c("fg"),
            activebackground=self._c("accent"), activeforeground=self._c("fg"),
            relief="flat", borderwidth=0, font=(FONT, SZ_INFO),
        )

    def _popup_free_menu(self, event):
        slug = self.selected_slug
        menu = self._menu()

        main = self._menu(menu)
        main.add_command(label="Set as main model",
                         command=self.set_main_model)
        menu.add_cascade(label="Main model", menu=main)

        add = self._menu(menu)
        add.add_command(label="at the end", command=lambda: self._add_fallback(slug, None))
        add.add_command(label="at the top (new #1)", command=lambda: self._add_fallback(slug, 0))
        menu.add_cascade(label="Add as new fallback", menu=add)

        chain = self.fallback_entries
        replace = self._menu(menu)
        if chain:
            for index, entry in enumerate(chain):
                label = f"{index + 1} · {entry.get('model', '?')}  (via {entry.get('provider', '?')})"
                replace.add_command(
                    label=label, command=lambda i=index: self._replace_fallback(slug, i)
                )
        else:
            replace.add_command(label="no fallbacks configured", state="disabled")
        menu.add_cascade(label="Replace fallback", menu=replace)

        menu.add_separator()
        menu.add_command(label="Copy model name", command=self.copy_selected)
        menu.add_command(label="Additional info", command=self.open_model_info)
        menu.tk_popup(event.x_root, event.y_root)
        menu.grab_release()

    def _provider_for(self, slug):
        """Provider for a new fallback, read off the model's own API route.

        The portal reports `source` per model and the OpenRouter models endpoint
        is OpenRouter by definition, so this is data rather than an assumption
        that everything is Nous.
        """
        row = self._selected_row() or next(
            (m for m in list(self.models) + list(self.promo_models)
             if m.get("name") == slug), None)
        provider = hermes_state.provider_for_route((row or {}).get("route"))
        if provider is None:
            self._flash_status(f"Cannot tell which provider serves {slug} — hit Refresh")
        return provider

    def _fallback_entry(self, slug, base=None):
        """A chain entry for `slug`, routed by the model's own API source.

        `base` carries over a slot's extra keys when replacing; provider and
        model always come from the route the API reported.
        """
        provider = self._provider_for(slug)
        if provider is None:
            return None
        entry = dict(base or {})
        entry["provider"] = provider
        entry["model"] = slug
        return entry

    def _add_fallback(self, slug, index):
        if self._fallback_busy:
            return
        try:
            chain = hermes_state.fallback_chain()
        except Exception as exc:  # noqa: BLE001
            self._fallback_failed(exc)
            return
        entry = self._fallback_entry(slug)
        if entry is None:
            return
        pos = len(chain) if index is None else max(0, min(index, len(chain)))
        chain.insert(pos, entry)
        self._write_fallbacks(chain, f"Added {slug} as fallback #{pos + 1}")

    def _replace_fallback(self, slug, index):
        if self._fallback_busy:
            return
        try:
            chain = hermes_state.fallback_chain()
        except Exception as exc:  # noqa: BLE001
            self._fallback_failed(exc)
            return
        if not 0 <= index < len(chain):
            self._flash_status("That fallback slot is gone — hit Refresh")
            return
        old = chain[index].get("model", "?")
        entry = self._fallback_entry(slug, chain[index])
        if entry is None:
            return
        chain[index] = entry
        self._write_fallbacks(chain, f"Replaced fallback #{index + 1}: {old} → {slug}")

    def _write_fallbacks(self, chain, note):
        self._fallback_busy = True
        self._flash_status("Writing fallback chain…")

        def work():
            try:
                hermes_state.set_fallbacks(chain)
            except Exception as exc:  # noqa: BLE001
                self._safe_after(0, lambda e=exc: self._fallback_failed(e))
                return
            self._safe_after(0, lambda: self._fallback_written(note))

        threading.Thread(target=work, daemon=True).start()

    def _fallback_written(self, note):
        self._fallback_busy = False
        self._flash_status(note)
        self._record_history("info", note)
        self._notify("Fallback chain", note, "ok")
        self.refresh_deep()

    def _fallback_failed(self, error):
        self._fallback_busy = False
        messagebox.showerror("Fallback update failed", str(error))
        self._flash_status("Fallback update failed")

    # ---------- config tab: drag to reorder, right-click to remove ----------

    def _on_cfg_hover(self, event):
        if self._drag_fb is not None:
            return
        item = self.tree2.identify_row(event.y)
        self.tree2.configure(cursor="fleur" if item in self._fb_chain else "")

    def _on_cfg_press(self, event):
        self._drag_fb = None
        if self._fallback_busy:
            return
        item = self.tree2.identify_row(event.y)
        if item is None or item not in self._fb_chain:
            return  # main and aux rows are not draggable
        self._drag_fb = {
            "item": item,
            "start_y": event.y,
            "active": False,
            "tags": tuple(self.tree2.item(item, "tags") or ()),
        }

    def _on_cfg_motion(self, event):
        drag = self._drag_fb
        if drag is None:
            return
        if not drag["active"]:
            if abs(event.y - drag["start_y"]) < 5:
                return
            drag["active"] = True
            self.tree2.configure(cursor="fleur")
            self.tree2.item(drag["item"], tags=("dragging",))
        target = self.tree2.identify_row(event.y)
        if target is None or target not in self._fb_chain or target == drag["item"]:
            return
        box = self.tree2.bbox(target)
        before = bool(box) and event.y < box[1] + box[3] / 2
        rel_target = self._fb_rows.index(target)
        rel_self = self._fb_rows.index(drag["item"])
        insert_at = rel_target if before else rel_target + 1
        if rel_self < insert_at:
            insert_at -= 1
        insert_at = max(0, min(insert_at, len(self._fb_rows) - 1))
        if insert_at == rel_self:
            return
        base = self.tree2.index(self._fb_rows[0])
        try:
            self.tree2.move(drag["item"], "", base + insert_at)
        except tk.TclError:
            self._cancel_drag()
            return
        self._fb_rows.insert(insert_at, self._fb_rows.pop(rel_self))

    def _on_cfg_release(self, event=None):
        drag = self._end_drag()
        if drag is None or not drag["active"]:
            return
        try:
            chain = hermes_state.fallback_chain()
        except Exception as exc:  # noqa: BLE001
            self._fallback_failed(exc)
            return
        order = [self._fb_chain[item] for item in self._fb_rows]
        if order == sorted(order):
            return
        self._write_fallbacks([chain[i] for i in order], "Reordered fallbacks")

    def _end_drag(self):
        """Clear the drag state and put the row's cursor and tags back."""
        drag = self._drag_fb
        self._drag_fb = None
        self.tree2.configure(cursor="")
        if drag is None:
            return None
        try:
            self.tree2.item(drag["item"], tags=drag["tags"])
        except tk.TclError:
            pass
        return drag

    def _cancel_drag(self):
        self._end_drag()

    def _on_cfg_rclick(self, event):
        item = self.tree2.identify_row(event.y)
        if item is None or item not in self._fb_chain:
            return  # main and aux rows get no menu
        index = self._fb_chain[item]
        self.tree2.selection_set(item)
        self.tree2.focus_set()
        self.selected_slug = _plain(self.tree2.item(item)["values"][1]).replace(" ", "")
        menu = self._menu()
        menu.add_command(
            label=f"Remove fallback #{index + 1}",
            command=lambda: self._remove_fallback(index),
        )
        menu.add_separator()
        menu.add_command(label="Copy model name", command=lambda: self.copy_row(self.tree2))
        menu.tk_popup(event.x_root, event.y_root)
        menu.grab_release()

    def _remove_fallback(self, index):
        if self._fallback_busy:
            return
        try:
            chain = hermes_state.fallback_chain()
        except Exception as exc:  # noqa: BLE001
            self._fallback_failed(exc)
            return
        if not 0 <= index < len(chain):
            self._flash_status("That fallback slot is gone — hit Refresh")
            return
        removed = chain.pop(index)
        self._write_fallbacks(chain, f"Removed fallback #{index + 1}: {removed.get('model', '?')}")

    # ---------- timers ----------

    def _apply_timers(self):
        self.ui["auto_models"] = bool(self.auto_models_var.get())
        self.ui["deep"] = bool(self.deep_var.get())
        save_ui_state(self.ui)
        if self._models_after_id:
            self.after_cancel(self._models_after_id)
            self._models_after_id = None
        if self._deep_after_id:
            self.after_cancel(self._deep_after_id)
            self._deep_after_id = None
        if self.auto_models_var.get():
            self._models_after_id = self.after(MODELS_REFRESH_MS, self._models_tick)
        if self.deep_var.get():
            self._deep_after_id = self.after(DEEP_REFRESH_MS, self._deep_tick)

    def _models_tick(self):
        self.refresh_models()
        if self.auto_models_var.get():
            self._models_after_id = self.after(MODELS_REFRESH_MS, self._models_tick)

    def _deep_tick(self):
        self.refresh_deep()
        if self.deep_var.get():
            self._deep_after_id = self.after(DEEP_REFRESH_MS, self._deep_tick)


if __name__ == "__main__":
    try:
        if _single_instance_gate():
            App().mainloop()
    except KeyboardInterrupt:
        pass
