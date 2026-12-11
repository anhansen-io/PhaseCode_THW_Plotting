"""
Desktop GUI for the THW plotting toolkit.

Three tabs:
  - Convert: pick CSV files and convert them to Feather in the background.
  - Plot: build a working set of Feather files with editable legend labels
    and colors, toggle which ones are shown, and plot voltage vs log(time)
    plus dV/d(log t) on shared, embedded matplotlib axes.
  - Linear Time Plot: same file/legend/color workflow, but voltage vs time
    and current vs time on linked, zoomable linear axes. Click a point to
    select its row index, then trim everything before it from the Feather
    file on disk.

Run with:  python thw_gui.py
"""
import csv
import json
import queue
import threading
import time
import traceback
import os
from pathlib import Path

import numpy as np
import pandas as pd

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser

import matplotlib
matplotlib.use("TkAgg")
import matplotlib.cm as cm
import matplotlib.colors as mcolors
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk # type: ignore
from matplotlib.figure import Figure

ROOT_DIR = Path(__file__).resolve().parent

from thw_core import load_file, derivatives, style_thw_axes 
from csv_feather_converter.csv_to_feather import convert_file, trim_feather_file
from feather_parquet_converter import feather_to_parquet

CONFIG_PATH = ROOT_DIR / ".thw_gui_config.json"
DEFAULT_FEATHER_DIR = ROOT_DIR / "data_feather"

DEFAULT_SIGMA = 10
DEFAULT_POINTS = 1000

COLOR_CYCLE = [
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
    "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
]


def _sequential_hexes(cmap, n=8, span=(0.35, 0.9)):
    """n evenly-spaced, harmonious shades from a single-hue colormap."""
    return [mcolors.to_hex(cmap(x)) for x in np.linspace(span[0], span[1], n)]


# Rows of preset color collections shown in the legend-color picker.
PALETTE_ROWS = [
    ("Qualitative", list(COLOR_CYCLE)),
    ("Blues", _sequential_hexes(cm.Blues)),
    ("Greens", _sequential_hexes(cm.Greens)),
    ("Oranges", _sequential_hexes(cm.Oranges)),
    ("Purples", _sequential_hexes(cm.Purples)),
    ("Reds", _sequential_hexes(cm.Reds)),
    ("Greys", _sequential_hexes(cm.Greys)),
]


def load_config():
    """Load config and convert relative JSON paths into absolute system paths."""
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text())
            
            # Dynamically resolve relative strings to absolute Paths at runtime
            for key, val in cfg.items():
                if isinstance(val, str) and not Path(val).is_absolute():
                    cfg[key] = str((ROOT_DIR / val).resolve())
            return cfg
        except (json.JSONDecodeError, OSError):
            return {}
    return {}

def save_config(cfg):
    """Convert absolute system paths back into relative paths before writing to JSON."""
    try:
        clean_cfg = {}
        for key, val in cfg.items():
            if isinstance(val, str):
                val_path = Path(val)
                # If the path lives inside or near ROOT_DIR, make it relative
                if val_path.is_absolute():
                    try:
                        # Compute relative path against ROOT_DIR
                        relative = os.path.relpath(val_path, ROOT_DIR)
                        # Normalize backslashes for cross-platform compatibility
                        clean_cfg[key] = relative.replace("\\", "/")
                        continue
                    except ValueError:
                        pass # Kept absolute if on a completely different drive
            clean_cfg[key] = val
            
        CONFIG_PATH.write_text(json.dumps(clean_cfg, indent=2))
    except OSError:
        pass

def update_config(**kwargs):
    """Read-modify-write the shared config file. Several tabs persist
    different keys into the same file; reading fresh before writing avoids
    one tab's stale in-memory snapshot clobbering another tab's key."""
    cfg = load_config()
    cfg.update(kwargs)
    save_config(cfg)
    return cfg


class FeatherConverterTab(ttk.Frame):
    """Select CSV files and convert them to Feather files in the background."""

    def __init__(self, parent, on_converted=None):
        super().__init__(parent, padding=10)
        self.on_converted = on_converted
        self.cfg = load_config()
        self.csv_files = []
        self._worker = None
        self._queue = queue.Queue()

        self._build_ui()
        self._poll_queue()

    def _build_ui(self):
        btn_row = ttk.Frame(self)
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="Add CSV Files...", command=self._add_files).pack(side="left")
        ttk.Button(btn_row, text="Add Folder...", command=self._add_folder).pack(side="left", padx=(6, 0))
        ttk.Button(btn_row, text="Remove Selected", command=self._remove_selected).pack(side="left", padx=(6, 0))
        ttk.Button(btn_row, text="Clear All", command=self._clear_all).pack(side="left", padx=(6, 0))

        self.tree = ttk.Treeview(
            self, columns=("status",), show="tree headings", height=8, selectmode="extended"
        )
        self.tree.heading("#0", text="CSV file")
        self.tree.heading("status", text="Status")
        self.tree.column("#0", width=480, anchor="w")
        self.tree.column("status", width=140, anchor="w")
        self.tree.pack(fill="both", expand=True, pady=(8, 8))

        out_row = ttk.Frame(self)
        out_row.pack(fill="x")
        ttk.Label(out_row, text="Output folder:").pack(side="left")
        self.output_var = tk.StringVar(value=self.cfg.get("output_folder", str(DEFAULT_FEATHER_DIR)))
        ttk.Entry(out_row, textvariable=self.output_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(out_row, text="Browse...", command=self._browse_output).pack(side="left")

        conv_row = ttk.Frame(self)
        conv_row.pack(fill="x", pady=(8, 0))
        self.convert_btn = ttk.Button(conv_row, text="Convert", command=self._start_conversion)
        self.convert_btn.pack(side="left")
        self.progress = ttk.Progressbar(conv_row, mode="indeterminate")
        self.progress.pack(side="left", fill="x", expand=True, padx=8)
        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(conv_row, textvariable=self.status_var).pack(side="left")

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(log_frame, height=8, state="disabled", wrap="word")
        log_scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select CSV files",
            initialdir=self.cfg.get("csv_folder", str(ROOT_DIR)),
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not paths:
            return
        self.cfg = update_config(csv_folder=str(Path(paths[0]).parent))
        self._add_paths(Path(p) for p in paths)

    def _add_folder(self):
        folder = filedialog.askdirectory(
            title="Select folder of CSV files", initialdir=self.cfg.get("csv_folder", str(ROOT_DIR))
        )
        if not folder:
            return
        self.cfg = update_config(csv_folder=folder)
        self._add_paths(sorted(Path(folder).glob("*.csv")))

    def _add_paths(self, paths):
        existing = set(self.csv_files)
        for p in paths:
            if p in existing:
                continue
            self.csv_files.append(p)
            self.tree.insert("", "end", iid=str(p), text=p.name, values=("Pending",))
            existing.add(p)

    def _remove_selected(self):
        for iid in self.tree.selection():
            self.csv_files = [p for p in self.csv_files if str(p) != iid]
            self.tree.delete(iid)

    def _clear_all(self):
        self.csv_files.clear()
        for iid in self.tree.get_children():
            self.tree.delete(iid)

    def _browse_output(self):
        folder = filedialog.askdirectory(
            title="Select output folder", initialdir=self.output_var.get() or str(ROOT_DIR)
        )
        if folder:
            self.output_var.set(folder)

    def _start_conversion(self):
        if self._worker and self._worker.is_alive():
            messagebox.showinfo("Conversion running", "A conversion is already in progress.")
            return
        if not self.csv_files:
            messagebox.showwarning("No files", "Add at least one CSV file to convert.")
            return
        out_dir = self.output_var.get().strip()
        if not out_dir:
            messagebox.showwarning("No output folder", "Choose an output folder for the Feather files.")
            return
        self.cfg = update_config(output_folder=out_dir)

        for p in self.csv_files:
            self.tree.item(str(p), values=("Pending",))
        self._log_clear()
        self.convert_btn.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("Starting...")

        self._worker = threading.Thread(
            target=self._convert_worker, args=(list(self.csv_files), out_dir), daemon=True
        )
        self._worker.start()

    def _convert_worker(self, files, out_dir):
        for csv_path in files:
            self._queue.put(("status", csv_path, "Converting..."))
            start = time.time()
            try:
                feather_path = convert_file(csv_path, out_dir)
                elapsed = time.time() - start
                self._queue.put(("status", csv_path, "Done"))
                self._queue.put(("log", f"Converted {csv_path.name} -> {feather_path.name} ({elapsed:.1f}s)"))
            except Exception as exc:
                self._queue.put(("status", csv_path, "Error"))
                self._queue.put(("log", f"FAILED {csv_path.name}: {exc}"))
                self._queue.put(("log", traceback.format_exc()))
        self._queue.put(("finished", out_dir))

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                kind = item[0]
                if kind == "status":
                    _, path, status = item
                    if self.tree.exists(str(path)):
                        self.tree.item(str(path), values=(status,))
                    self.status_var.set(f"{path.name}: {status}")
                elif kind == "log":
                    self._log_append(item[1])
                elif kind == "finished":
                    out_dir = item[1]
                    self.progress.stop()
                    self.convert_btn.configure(state="normal")
                    self.status_var.set("Finished")
                    self._log_append("All conversions finished.")
                    if self.on_converted:
                        self.on_converted(out_dir)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _log_append(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _log_clear(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

# Add to imports:
# from feather_to_parquet import FeatherToParquetConverter


# Add to imports:
# from feather_to_parquet import feather_to_parquet


class ParquetConverterTab(ttk.Frame):
    """Select Feather files and convert them to Parquet files in the background."""

    def __init__(self, parent, on_converted=None):
        super().__init__(parent, padding=10)
        self.on_converted = on_converted
        self.cfg = load_config()
        self.feather_files = []
        self._worker = None
        self._queue = queue.Queue()

        self._build_ui()
        self._poll_queue()

    def _build_ui(self):
        btn_row = ttk.Frame(self)
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="Add Feather Files...", command=self._add_files).pack(side="left")
        ttk.Button(btn_row, text="Add Folder...", command=self._add_folder).pack(side="left", padx=(6, 0))
        ttk.Button(btn_row, text="Remove Selected", command=self._remove_selected).pack(side="left", padx=(6, 0))
        ttk.Button(btn_row, text="Clear All", command=self._clear_all).pack(side="left", padx=(6, 0))

        self.tree = ttk.Treeview(
            self, columns=("status",), show="tree headings", height=8, selectmode="extended"
        )
        self.tree.heading("#0", text="Feather file")
        self.tree.heading("status", text="Status")
        self.tree.column("#0", width=480, anchor="w")
        self.tree.column("status", width=140, anchor="w")
        self.tree.pack(fill="both", expand=True, pady=(8, 8))

        out_row = ttk.Frame(self)
        out_row.pack(fill="x")
        ttk.Label(out_row, text="Output folder:").pack(side="left")
        self.output_var = tk.StringVar(value=self.cfg.get("parquet_folder", str(ROOT_DIR / "parquet")))
        ttk.Entry(out_row, textvariable=self.output_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(out_row, text="Browse...", command=self._browse_output).pack(side="left")

        conv_row = ttk.Frame(self)
        conv_row.pack(fill="x", pady=(8, 0))
        self.convert_btn = ttk.Button(conv_row, text="Convert", command=self._start_conversion)
        self.convert_btn.pack(side="left")
        self.progress = ttk.Progressbar(conv_row, mode="indeterminate")
        self.progress.pack(side="left", fill="x", expand=True, padx=8)
        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(conv_row, textvariable=self.status_var).pack(side="left")

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(log_frame, height=8, state="disabled", wrap="word")
        log_scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select Feather files",
            initialdir=self.cfg.get("output_folder", str(ROOT_DIR)),
            filetypes=[("Feather files", "*.feather"), ("All files", "*.*")],
        )
        if not paths:
            return
        self._add_paths(Path(p) for p in paths)

    def _add_folder(self):
        folder = filedialog.askdirectory(
            title="Select folder of Feather files", initialdir=self.cfg.get("output_folder", str(ROOT_DIR))
        )
        if not folder:
            return
        self._add_paths(sorted(Path(folder).glob("*.feather")))

    def _add_paths(self, paths):
        existing = set(self.feather_files)
        for p in paths:
            if p in existing:
                continue
            self.feather_files.append(p)
            self.tree.insert("", "end", iid=str(p), text=p.name, values=("Pending",))
            existing.add(p)

    def _remove_selected(self):
        for iid in self.tree.selection():
            self.feather_files = [p for p in self.feather_files if str(p) != iid]
            self.tree.delete(iid)

    def _clear_all(self):
        self.feather_files.clear()
        for iid in self.tree.get_children():
            self.tree.delete(iid)

    def _browse_output(self):
        folder = filedialog.askdirectory(
            title="Select output folder", initialdir=self.output_var.get() or str(ROOT_DIR)
        )
        if folder:
            self.output_var.set(folder)

    def _start_conversion(self):
        if self._worker and self._worker.is_alive():
            messagebox.showinfo("Conversion running", "A conversion is already in progress.")
            return
        if not self.feather_files:
            messagebox.showwarning("No files", "Add at least one Feather file to convert.")
            return
        out_dir = self.output_var.get().strip()
        if not out_dir:
            messagebox.showwarning("No output folder", "Choose an output folder for the Parquet files.")
            return
        self.cfg = update_config(parquet_folder=out_dir)

        for p in self.feather_files:
            self.tree.item(str(p), values=("Pending",))
        self._log_clear()
        self.convert_btn.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("Starting...")

        self._worker = threading.Thread(
            target=self._convert_worker, args=(list(self.feather_files), out_dir), daemon=True
        )
        self._worker.start()

    def _convert_worker(self, files, out_dir):
        for feather_path in files:
            self._queue.put(("status", feather_path, "Converting..."))
            start = time.time()
            try:
                parquet_path = feather_to_parquet(feather_path, out_dir) #type: ignore
                elapsed = time.time() - start
                self._queue.put(("status", feather_path, "Done"))
                self._queue.put(("log", f"Converted {feather_path.name} -> {parquet_path.name} ({elapsed:.1f}s)"))
            except Exception as exc:
                self._queue.put(("status", feather_path, "Error"))
                self._queue.put(("log", f"FAILED {feather_path.name}: {exc}"))
                self._queue.put(("log", traceback.format_exc()))
        self._queue.put(("finished", out_dir))

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                kind = item[0]
                if kind == "status":
                    _, path, status = item
                    if self.tree.exists(str(path)):
                        self.tree.item(str(path), values=(status,))
                    self.status_var.set(f"{path.name}: {status}")
                elif kind == "log":
                    self._log_append(item[1])
                elif kind == "finished":
                    out_dir = item[1]
                    self.progress.stop()
                    self.convert_btn.configure(state="normal")
                    self.status_var.set("Finished")
                    self._log_append("All conversions finished.")
                    if self.on_converted:
                        self.on_converted(out_dir)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _log_append(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _log_clear(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")


class PaletteColorDialog(tk.Toplevel):
    """Modal picker showing rows of coordinated preset palettes, with a
    fallback to the OS color chooser for a fully custom color."""

    def __init__(self, parent, current=None):
        super().__init__(parent)
        self.title("Choose legend color")
        self.resizable(False, False)
        self.transient(parent)
        self.result = None
        self._current = current

        container = ttk.Frame(self, padding=12)
        container.pack(fill="both", expand=True)

        n_cols = max(len(colors) for _, colors in PALETTE_ROWS) + 1
        self.hover_var = tk.StringVar(value="")

        for row_idx, (name, colors) in enumerate(PALETTE_ROWS):
            ttk.Label(container, text=name, width=12, anchor="w").grid(
                row=row_idx, column=0, sticky="w", padx=(0, 8), pady=3
            )
            for col_idx, color in enumerate(colors):
                is_current = current is not None and color.lower() == current.lower()
                swatch = tk.Frame(
                    container,
                    background=color,
                    width=28,
                    height=20,
                    cursor="hand2",
                    highlightthickness=3 if is_current else 1,
                    highlightbackground="#000000" if is_current else "#999999",
                    highlightcolor="#000000" if is_current else "#999999",
                )
                swatch.grid(row=row_idx, column=col_idx + 1, padx=3, pady=3)
                swatch.bind("<Button-1>", lambda e, c=color: self._choose(c))
                swatch.bind("<Enter>", lambda e, c=color: self.hover_var.set(c))
                swatch.bind("<Leave>", lambda e: self.hover_var.set(""))

        bottom = ttk.Frame(container)
        bottom.grid(row=len(PALETTE_ROWS), column=0, columnspan=n_cols, sticky="ew", pady=(10, 0))
        ttk.Label(bottom, textvariable=self.hover_var, foreground="#666666", width=10).pack(side="left")
        ttk.Button(bottom, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bottom, text="Custom color...", command=self._choose_custom).pack(side="right", padx=(0, 6))

        self.update_idletasks()
        x = parent.winfo_rootx() + 40
        y = parent.winfo_rooty() + 40
        self.geometry(f"+{x}+{y}")

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grab_set()

    def _choose(self, color):
        self.result = color
        self.destroy()

    def _choose_custom(self):
        _, hex_color = colorchooser.askcolor(color=self._current, title="Choose legend color", parent=self)
        if hex_color:
            self.result = hex_color
        self.destroy()


def choose_palette_color(parent, current=None):
    """Show the palette picker and return the chosen hex color, or None."""
    dialog = PaletteColorDialog(parent, current=current)
    parent.wait_window(dialog)
    return dialog.result


class PlotItem:
    __slots__ = ("path", "legend", "color", "enabled")

    def __init__(self, path, legend, color, enabled=True):
        self.path = path
        self.legend = legend
        self.color = color
        self.enabled = enabled


class FileListPlotTab(ttk.Frame):
    """Shared machinery for tabs that browse a folder of Feather files,
    build a plot list with editable legend/color and on/off toggles, and
    render an embedded matplotlib figure with a Save Graph button.

    Subclasses implement `plot()` and may override `_build_extra_controls()`
    to add tab-specific widgets into the options row, and
    `_after_canvas_created()` to hook up extra canvas event bindings.
    """

    FEATHER_FOLDER_CONFIG_KEY = "feather_folder"

    def __init__(self, parent):
        super().__init__(parent, padding=10)
        self.cfg = load_config()
        self.available_files = []
        self.items = {}
        self._color_idx = 0

        self._build_common_ui()

    def _build_common_ui(self):
        folder_row = ttk.Frame(self)
        folder_row.pack(fill="x")
        ttk.Label(folder_row, text="Feather folder:").pack(side="left")
        self.folder_var = tk.StringVar()
        ttk.Entry(folder_row, textvariable=self.folder_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(folder_row, text="Browse...", command=self._browse_folder).pack(side="left")
        ttk.Button(folder_row, text="Refresh", command=self._refresh_available).pack(side="left", padx=(6, 0))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(8, 8))

        left = ttk.LabelFrame(body, text="Available Feather files (double-click or Add-> to use)")
        left.pack(side="left", fill="both", expand=True)
        self.available_list = tk.Listbox(left, selectmode="extended", exportselection=False)
        avail_scroll = ttk.Scrollbar(left, command=self.available_list.yview)
        self.available_list.configure(yscrollcommand=avail_scroll.set)
        self.available_list.pack(side="left", fill="both", expand=True)
        avail_scroll.pack(side="right", fill="y")
        self.available_list.bind("<Double-Button-1>", lambda e: self._add_to_plot_list())

        mid = ttk.Frame(body)
        mid.pack(side="left", fill="y", padx=6)
        ttk.Button(mid, text="Add ->", command=self._add_to_plot_list).pack(pady=4)
        ttk.Button(mid, text="<- Remove", command=self._remove_from_plot_list).pack(pady=4)

        right = ttk.LabelFrame(
            body, text="Plot list  (click name to toggle on/off, double-click Legend/Color to edit)"
        )
        right.pack(side="left", fill="both", expand=True)

        self.tree = ttk.Treeview(
            right, columns=("legend", "color"), show="tree headings", selectmode="extended"
        )
        self.tree.heading("#0", text="On / File")
        self.tree.heading("legend", text="Legend label")
        self.tree.heading("color", text="Color")
        self.tree.column("#0", width=220, anchor="w")
        self.tree.column("legend", width=180, anchor="w")
        self.tree.column("color", width=90, anchor="center")
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll = ttk.Scrollbar(right, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-Button-1>", self._on_tree_double_click)

        opts = ttk.Frame(self)
        opts.pack(fill="x")
        self._build_extra_controls(opts)

        ttk.Button(opts, text="Select All", command=lambda: self._set_all_enabled(True)).pack(
            side="left", padx=(12, 0)
        )
        ttk.Button(opts, text="Select None", command=lambda: self._set_all_enabled(False)).pack(
            side="left", padx=(4, 0)
        )
        ttk.Button(opts, text="Plot", command=self.plot).pack(side="right")
        ttk.Button(opts, text="Save Graph...", command=self._save_graph).pack(side="right", padx=(0, 6))
        self._build_post_buttons_controls(opts)

        self._build_pre_figure_controls(self)

        fig_frame = ttk.Frame(self)
        fig_frame.pack(fill="both", expand=True)
        self.figure = Figure(figsize=(8, 6), dpi=100)
        self.canvas = FigureCanvasTkAgg(self.figure, master=fig_frame)
        self.canvas.get_tk_widget().pack(side="top", fill="both", expand=True)
        NavigationToolbar2Tk(self.canvas, fig_frame).update()

        self._after_canvas_created()

    def _build_extra_controls(self, opts_frame):
        """Hook for subclasses to add tab-specific controls into the options row."""

    def _build_pre_figure_controls(self, parent):
        """Hook for subclasses to add a row between the options row and the figure."""

    def _build_post_buttons_controls(self, opts_frame):
        """Hook for subclasses to add right-aligned buttons to the left of
        Plot/Save Graph (called after those are packed, so side="right"
        widgets added here land just left of them)."""

    def _after_canvas_created(self):
        """Hook for subclasses that need extra canvas event bindings."""

    def plot(self):
        raise NotImplementedError

    # -- folder / available list -------------------------------------------
    def set_folder(self, folder, rescan=False):
        self.folder_var.set(folder)
        if rescan:
            self._refresh_available()

    def _browse_folder(self):
        folder = filedialog.askdirectory(
            title="Select folder containing Feather files", initialdir=self.folder_var.get() or str(ROOT_DIR)
        )
        if folder:
            self.set_folder(folder)
            self.cfg = update_config(**{self.FEATHER_FOLDER_CONFIG_KEY: folder})
            self._refresh_available()

    def _refresh_available(self):
        folder = Path(self.folder_var.get())
        self.available_list.delete(0, "end")
        self.available_files = []
        if folder.exists():
            self.available_files = sorted(folder.rglob("*.feather"))
            for p in self.available_files:
                label = str(p.relative_to(folder)) if p.is_relative_to(folder) else str(p)
                self.available_list.insert("end", label)

    # -- plot list -----------------------------------------------------------
    def _next_color(self):
        color = COLOR_CYCLE[self._color_idx % len(COLOR_CYCLE)]
        self._color_idx += 1
        return color

    def _tree_text(self, item):
        mark = "☑" if item.enabled else "☐"
        return f"{mark} {item.path.name}"

    def _apply_row_color(self, iid, color):
        """Tint a plot-list row's text to match its assigned plot color, so
        the file name / legend / hex text visually preview the line color."""
        self.tree.tag_configure(iid, foreground=color)

    def _add_to_plot_list(self):
        for idx in self.available_list.curselection():
            path = self.available_files[idx]
            key = str(path)
            if key in self.items:
                continue
            item = PlotItem(path=path, legend=path.stem, color=self._next_color())
            self.items[key] = item
            self.tree.insert(
                "", "end", iid=key, text=self._tree_text(item),
                values=(item.legend, item.color), tags=(key,),
            )
            self._apply_row_color(key, item.color)

    def _remove_from_plot_list(self):
        for iid in self.tree.selection():
            self.items.pop(iid, None)
            self.tree.delete(iid)

    def _set_all_enabled(self, enabled):
        for iid, item in self.items.items():
            item.enabled = enabled
            self.tree.item(iid, text=self._tree_text(item))

    def _on_tree_click(self, event):
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not row or row not in self.items:
            return
        if col == "#0":
            item = self.items[row]
            item.enabled = not item.enabled
            self.tree.item(row, text=self._tree_text(item))

    def _on_tree_double_click(self, event):
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not row or row not in self.items:
            return
        if col == "#1":
            self._begin_edit_legend(row)
        elif col == "#2":
            self._begin_edit_color(row)

    def _begin_edit_legend(self, row):
        item = self.items.get(row)
        if item is None:
            return
        bbox = self.tree.bbox(row, "legend")
        if not bbox:
            return
        x, y, w, h = bbox
        var = tk.StringVar(value=item.legend)
        entry = ttk.Entry(self.tree, textvariable=var)
        entry.place(x=x, y=y, width=w, height=h)
        entry.focus_set()
        entry.select_range(0, "end")
        state = {"done": False}

        def finish(save):
            if state["done"]:
                return
            state["done"] = True
            if save:
                item.legend = var.get().strip() or item.path.stem
                self.tree.set(row, "legend", item.legend)
            entry.destroy()

        entry.bind("<Return>", lambda e: finish(True))
        entry.bind("<Escape>", lambda e: finish(False))
        entry.bind("<FocusOut>", lambda e: finish(True))

    def _begin_edit_color(self, row):
        item = self.items.get(row)
        if item is None:
            return
        hex_color = choose_palette_color(self, current=item.color)
        if hex_color:
            item.color = hex_color
            self.tree.set(row, "color", item.color)
            self._apply_row_color(row, item.color)

    # -- save --------------------------------------------------------------
    def _save_graph(self):
        if not self.figure.get_axes():
            messagebox.showwarning("Nothing to save", "Plot something first, then save.")
            return

        path = filedialog.asksaveasfilename(
            title="Save graph as",
            initialdir=self.cfg.get("save_folder", str(ROOT_DIR)),
            defaultextension=".png",
            filetypes=[("PNG image", "*.png"), ("SVG vector image", "*.svg")],
        )
        if not path:
            return

        try:
            self.figure.savefig(path, dpi=200, bbox_inches="tight")
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Save failed", f"Could not save graph: {exc}")
            return

        self.cfg = update_config(save_folder=str(Path(path).parent))
        messagebox.showinfo("Saved", f"Graph saved to:\n{path}")


class PlotTab(FileListPlotTab):
    """Voltage vs log(time) plus dV/d(log t), for comparing trials."""

    def __init__(self, parent):
        self.series_cache = {}
        super().__init__(parent)
        self.set_folder(self.cfg.get(self.FEATHER_FOLDER_CONFIG_KEY, str(DEFAULT_FEATHER_DIR)), rescan=True)

    def _build_extra_controls(self, opts):
        ttk.Label(opts, text="Title:").pack(side="left")
        self.title_var = tk.StringVar(value="THW Voltage")
        ttk.Entry(opts, textvariable=self.title_var, width=18).pack(side="left", padx=(4, 12))

        self.show_derivative_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Show derivative panel", variable=self.show_derivative_var).pack(side="left")

        ttk.Label(opts, text="Smoothing sigma:").pack(side="left", padx=(12, 4))
        self.sigma_var = tk.IntVar(value=DEFAULT_SIGMA)
        ttk.Spinbox(opts, from_=0, to=500, textvariable=self.sigma_var, width=6).pack(side="left")

        ttk.Label(opts, text="Points:").pack(side="left", padx=(8, 4))
        self.points_var = tk.IntVar(value=DEFAULT_POINTS)
        ttk.Spinbox(opts, from_=500, to=100000, increment=500, textvariable=self.points_var, width=7).pack(side="left")


    def _build_post_buttons_controls(self, opts):
        ttk.Button(opts, text="Inspect / Edit Graph...", command=self._open_inspector).pack(
            side="right", padx=(0, 6)
        )
        ttk.Button(opts, text="Export CSV...", command=self._open_exporter).pack(
            side="right", padx=(0, 6)
        )



    def _open_inspector(self):
        enabled_items = [item for item in self.items.values() if item.enabled]
        if not enabled_items:
            messagebox.showwarning("Nothing to plot", "Enable at least one file in the plot list first.")
            return
        GraphInspectorWindow(self)


    # -- exporting ------------------------------------------------------------
    EXPORT_COLUMNS = ["time_s", "voltage_V", "time_s (deriv)", "dV/d(log t) (V/decade)"]
    
    def _build_export_block(self, item, sigma):
        t, v = self._get_series(item.path, sigma)
        t, v = np.asarray(t), np.asarray(v)

        log_t, dv = derivatives(t, v)

        return pd.DataFrame({
            self.EXPORT_COLUMNS[0]: t,
            self.EXPORT_COLUMNS[1]: v,
            self.EXPORT_COLUMNS[2]: 10 ** log_t,
            self.EXPORT_COLUMNS[3]: dv,
        })
    
    def _open_exporter(self):
        enabled_items = [item for item in self.items.values() if item.enabled]
        if not enabled_items:
            messagebox.showwarning("Nothing to export", "Enable at least one file in the plot list.")
            return

        path = filedialog.asksaveasfilename(
            title="Export data as CSV",
            initialdir=self.cfg.get("export_folder", self.cfg.get("save_folder", str(ROOT_DIR))),
            initialfile="thw_export.csv",
            defaultextension=".csv",
            filetypes=[("CSV file", "*.csv")],
        )
        if not path:
            return

        sigma = self.sigma_var.get()
        n_bins = self._get_n_bins()
        try:
            blocks, title_row = [], []
            for item in enabled_items:
                blocks.append(self._build_export_block(item, sigma))
                title_row += [item.path.stem, "", "", ""]  # use item.legend for legend labels

            combined = pd.concat(blocks, axis=1)  # shorter series padded with blanks

            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow([self._smoothing_note(sigma, n_bins)])
                writer.writerow(title_row)
                writer.writerow(list(combined.columns))
                combined.to_csv(f, header=False, index=False, lineterminator="\n")
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Export failed", f"Could not export CSV: {exc}")
            return

        self.cfg = update_config(export_folder=str(Path(path).parent))
        messagebox.showinfo("Exported", f"CSV saved to:\n{path}")

    @staticmethod
    def _smoothing_note(sigma, n_bins):
        """One-line description of how the exported data was processed."""
        if sigma > 0:
            smoothing = f"Gaussian smoothing sigma={sigma} bins"
        else:
            smoothing = "No smoothing (sigma=0)"
        return (
            f"{smoothing}; averaged into up to {n_bins} log-spaced time bins; "
            f"derivative = dV/d(log10 t) of the smoothed data"
        )

            
    # -- plotting ------------------------------------------------------------
    def _get_n_bins(self):
        try:
            return max(10, int(self.points_var.get()))
        except (tk.TclError, ValueError):
            return DEFAULT_POINTS

    def _get_series(self, path, sigma, n_bins=None):
        if n_bins is None:
            n_bins = self._get_n_bins()
        key = (str(path), sigma, n_bins)
        if key not in self.series_cache:
            self.series_cache[key] = load_file(path, sigma=sigma, n_bins=n_bins)
        return self.series_cache[key]

    def plot(self):
        enabled_items = [item for item in self.items.values() if item.enabled]
        if not enabled_items:
            messagebox.showwarning("Nothing to plot", "Enable at least one file in the plot list.")
            return

        sigma = self.sigma_var.get()
        show_deriv = self.show_derivative_var.get()
        self.figure.clear()

        try:
            if show_deriv:
                ax1 = self.figure.add_subplot(2, 1, 1)
                ax2 = self.figure.add_subplot(2, 1, 2, sharex=ax1)
            else:
                ax1 = self.figure.add_subplot(1, 1, 1)
                ax2 = None

            for item in enabled_items:
                t, v = self._get_series(item.path, sigma)
                ax1.plot(t, v, linewidth=1.5, label=item.legend, color=item.color)
                if ax2 is not None:
                    log_t, dv = derivatives(t, v)
                    ax2.plot(10 ** log_t, dv, linewidth=1.5, label=item.legend, color=item.color)

            style_thw_axes(ax1, self.title_var.get() or "Voltage")
            if ax2 is not None:
                style_thw_axes(ax2, "dV/d(log t)", ylabel="dV/d(log t) (V/decade)")

            self.figure.tight_layout()
            self.canvas.draw()
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Plot error", f"Failed to plot: {exc}")


class GraphInspectorWindow(tk.Toplevel):
    """A larger, independent copy of the current graph for closer
    inspection: zoom/pan (scroll-to-zoom plus the standard toolbar),
    editable titles/axis labels, an adjustable aspect ratio, and per-series
    color editing, before saving.

    Color edits write back onto the same PlotItem objects the Plot tab
    uses, so the plot list stays in sync.
    """

    ASPECT_PRESETS = {
        "4:3": (10.0, 7.5),
        "16:9": (12.0, 6.75),
        "1:1 Square": (8.0, 8.0),
        "3:2": (10.0, 6.6667),
        "Tall 7:10": (7.0, 10.0),
    }

    # Extra room the window needs beyond the raw canvas pixel size, to fit
    # the sidebar / toolbar / padding without Tk clipping the canvas (which
    # would otherwise make matplotlib silently shrink the figure to fit).
    SIDEBAR_ALLOWANCE_W = 320
    CHROME_ALLOWANCE_H = 120

    def __init__(self, plot_tab):
        super().__init__(plot_tab)
        self.plot_tab = plot_tab
        self.dpi = 100
        self._ax1 = None
        self._ax2 = None
        self._home = {}

        self.items_snapshot = [item for item in plot_tab.items.values() if item.enabled]

        self.title("Graph Inspector")
        self.minsize(900, 600)

        self._build_ui()
        self._resize_window_for_figure(*self.figure.get_size_inches())
        self._render()

    def _resize_window_for_figure(self, w_in, h_in):
        """Grow the window (never shrink) so the canvas can actually render
        at (w_in, h_in) inches without Tk clipping it to a smaller area."""
        canvas_w = int(w_in * self.dpi)
        canvas_h = int(h_in * self.dpi)
        self.update_idletasks()
        needed_w = canvas_w + self.SIDEBAR_ALLOWANCE_W
        needed_h = canvas_h + self.CHROME_ALLOWANCE_H
        win_w = max(self.winfo_width(), needed_w)
        win_h = max(self.winfo_height(), needed_h)
        self.geometry(f"{win_w}x{win_h}")
        self.update_idletasks()

    def _build_ui(self):
        self.figure = Figure(dpi=self.dpi)
        self.figure.set_size_inches(10.0, 7.0)

        container = ttk.Frame(self, padding=8)
        container.pack(fill="both", expand=True)

        sidebar = ttk.Frame(container, width=270)
        sidebar.pack(side="left", fill="y", padx=(0, 8))
        sidebar.pack_propagate(False)

        self._build_labels_section(sidebar)
        self._build_aspect_section(sidebar)
        self._build_colors_section(sidebar)

        ttk.Button(sidebar, text="Apply Changes", command=self._apply_changes).pack(fill="x", pady=(10, 4))
        ttk.Button(sidebar, text="Reset View", command=self._reset_view).pack(fill="x", pady=4)
        ttk.Button(sidebar, text="Save Graph...", command=self._save_graph).pack(fill="x", pady=4)
        ttk.Button(sidebar, text="Close", command=self.destroy).pack(fill="x", pady=(4, 0))

        ttk.Label(
            sidebar,
            text=(
                "Tip: scroll over a panel to zoom at the cursor. The toolbar below the "
                "graph also has pan and drag-to-zoom-box tools."
            ),
            foreground="#555555",
            wraplength=250,
            justify="left",
        ).pack(fill="x", pady=(12, 0))

        right = ttk.Frame(container)
        right.pack(side="left", fill="both", expand=True)

        self.canvas = FigureCanvasTkAgg(self.figure, master=right)
        self.canvas.get_tk_widget().pack()
        NavigationToolbar2Tk(self.canvas, right).update()
        self.canvas.mpl_connect("scroll_event", self._on_scroll)

    def _build_labels_section(self, parent):
        frame = ttk.LabelFrame(parent, text="Labels")
        frame.pack(fill="x")

        show_deriv = self.plot_tab.show_derivative_var.get()

        ttk.Label(frame, text="X axis label:").pack(anchor="w", padx=4, pady=(4, 0))
        self.xlabel_var = tk.StringVar(value="Time (s)")
        ttk.Entry(frame, textvariable=self.xlabel_var).pack(fill="x", padx=4, pady=(0, 4))

        ttk.Label(frame, text="Panel 1 title:").pack(anchor="w", padx=4)
        self.title1_var = tk.StringVar(value=self.plot_tab.title_var.get() or "Voltage")
        ttk.Entry(frame, textvariable=self.title1_var).pack(fill="x", padx=4, pady=(0, 4))

        ttk.Label(frame, text="Panel 1 Y label:").pack(anchor="w", padx=4)
        self.ylabel1_var = tk.StringVar(value="Voltage (V)")
        ttk.Entry(frame, textvariable=self.ylabel1_var).pack(fill="x", padx=4, pady=(0, 4))

        self.title2_var = tk.StringVar(value="dV/d(log t)")
        self.ylabel2_var = tk.StringVar(value="dV/d(log t) (V/decade)")
        if show_deriv:
            ttk.Label(frame, text="Panel 2 title:").pack(anchor="w", padx=4)
            ttk.Entry(frame, textvariable=self.title2_var).pack(fill="x", padx=4, pady=(0, 4))

            ttk.Label(frame, text="Panel 2 Y label:").pack(anchor="w", padx=4)
            ttk.Entry(frame, textvariable=self.ylabel2_var).pack(fill="x", padx=4, pady=(0, 4))

    def _build_aspect_section(self, parent):
        frame = ttk.LabelFrame(parent, text="Aspect Ratio")
        frame.pack(fill="x", pady=(8, 0))

        self.aspect_var = tk.StringVar(value="Custom")
        combo = ttk.Combobox(
            frame, textvariable=self.aspect_var, state="readonly",
            values=list(self.ASPECT_PRESETS.keys()) + ["Custom"],
        )
        combo.pack(fill="x", padx=4, pady=(4, 2))
        combo.bind("<<ComboboxSelected>>", self._on_aspect_preset)

        size_row = ttk.Frame(frame)
        size_row.pack(fill="x", padx=4, pady=(2, 6))
        ttk.Label(size_row, text="Width (in):").pack(side="left")
        self.width_var = tk.DoubleVar(value=self.figure.get_size_inches()[0])
        ttk.Spinbox(size_row, from_=2, to=30, increment=0.5, textvariable=self.width_var, width=6).pack(
            side="left", padx=(2, 10)
        )
        ttk.Label(size_row, text="Height (in):").pack(side="left")
        self.height_var = tk.DoubleVar(value=self.figure.get_size_inches()[1])
        ttk.Spinbox(size_row, from_=2, to=30, increment=0.5, textvariable=self.height_var, width=6).pack(
            side="left", padx=(2, 0)
        )

    def _on_aspect_preset(self, event=None):
        preset = self.aspect_var.get()
        if preset in self.ASPECT_PRESETS:
            w, h = self.ASPECT_PRESETS[preset]
            self.width_var.set(w)
            self.height_var.set(h)

    def _build_colors_section(self, parent):
        frame = ttk.LabelFrame(parent, text="Colors  (click a swatch to change)")
        frame.pack(fill="x", pady=(8, 0))
        for item in self.items_snapshot:
            row = ttk.Frame(frame)
            row.pack(fill="x", padx=4, pady=2)
            ttk.Label(row, text=item.legend, width=20, anchor="w").pack(side="left")
            swatch = tk.Frame(
                row, background=item.color, width=24, height=16, cursor="hand2",
                highlightthickness=1, highlightbackground="#999999",
            )
            swatch.pack(side="left", padx=4)
            swatch.bind("<Button-1>", lambda e, it=item, sw=swatch: self._edit_item_color(it, sw))

    def _edit_item_color(self, item, swatch):
        hex_color = choose_palette_color(self, current=item.color)
        if not hex_color:
            return
        item.color = hex_color
        swatch.configure(background=hex_color)

        key = str(item.path)
        if key in self.plot_tab.items:
            self.plot_tab.tree.set(key, "color", hex_color)
            self.plot_tab._apply_row_color(key, hex_color)

        self._render()

    # -- rendering -----------------------------------------------------------
    def _render(self):
        sigma = self.plot_tab.sigma_var.get()
        show_deriv = self.plot_tab.show_derivative_var.get()
        self.figure.clear()

        try:
            if show_deriv:
                ax1 = self.figure.add_subplot(2, 1, 1)
                ax2 = self.figure.add_subplot(2, 1, 2, sharex=ax1)
            else:
                ax1 = self.figure.add_subplot(1, 1, 1)
                ax2 = None

            for item in self.items_snapshot:
                t, v = self.plot_tab._get_series(item.path, sigma)
                ax1.plot(t, v, linewidth=1.5, label=item.legend, color=item.color)
                if ax2 is not None:
                    log_t, dv = derivatives(t, v)
                    ax2.plot(10 ** log_t, dv, linewidth=1.5, label=item.legend, color=item.color)

            style_thw_axes(
                ax1, self.title1_var.get() or "Voltage",
                xlabel=self.xlabel_var.get() or "Time (s)",
                ylabel=self.ylabel1_var.get() or "Voltage (V)",
            )
            if ax2 is not None:
                style_thw_axes(
                    ax2, self.title2_var.get() or "dV/d(log t)",
                    xlabel=self.xlabel_var.get() or "Time (s)",
                    ylabel=self.ylabel2_var.get() or "dV/d(log t) (V/decade)",
                )

            self._ax1, self._ax2 = ax1, ax2
            self.figure.tight_layout()
            self.canvas.draw()
            self._store_home_view()
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Plot error", f"Failed to render: {exc}")

    def _apply_changes(self):
        try:
            w = float(self.width_var.get())
            h = float(self.height_var.get())
            if w <= 0 or h <= 0:
                raise ValueError
        except (TypeError, ValueError):
            messagebox.showerror("Invalid size", "Width and height must be positive numbers (inches).")
            return

        self._resize_window_for_figure(w, h)
        self.figure.set_size_inches(w, h)
        self.canvas.get_tk_widget().configure(width=int(w * self.dpi), height=int(h * self.dpi))
        self.update_idletasks()
        self._render()

    # -- zoom / pan ------------------------------------------------------------
    def _store_home_view(self):
        self._home = {}
        for ax in (self._ax1, self._ax2):
            if ax is not None:
                self._home[ax] = (ax.get_xlim(), ax.get_ylim())

    def _reset_view(self):
        for ax, (xlim, ylim) in self._home.items():
            ax.set_xlim(xlim)
            ax.set_ylim(ylim)
        self.canvas.draw_idle()

    def _on_scroll(self, event):
        ax = event.inaxes
        if ax is None or event.xdata is None or event.ydata is None:
            return
        factor = 0.8 if event.button == "up" else 1.25

        xlo, xhi = ax.get_xlim()
        if ax.get_xscale() == "log":
            lxlo, lxhi, lxd = np.log10(xlo), np.log10(xhi), np.log10(event.xdata)
            width = (lxhi - lxlo) * factor
            relx = (lxd - lxlo) / (lxhi - lxlo)
            ax.set_xlim(10 ** (lxd - width * relx), 10 ** (lxd + width * (1 - relx)))
        else:
            width = (xhi - xlo) * factor
            relx = (event.xdata - xlo) / (xhi - xlo)
            ax.set_xlim(event.xdata - width * relx, event.xdata + width * (1 - relx))

        ylo, yhi = ax.get_ylim()
        yheight = (yhi - ylo) * factor
        rely = (event.ydata - ylo) / (yhi - ylo) if (yhi - ylo) else 0.5
        ax.set_ylim(event.ydata - yheight * rely, event.ydata + yheight * (1 - rely))

        self.canvas.draw_idle()

    # -- save --------------------------------------------------------------
    def _save_graph(self):
        if not self.figure.get_axes():
            messagebox.showwarning("Nothing to save", "Nothing is plotted yet.")
            return

        path = filedialog.asksaveasfilename(
            title="Save graph as",
            initialdir=self.plot_tab.cfg.get("save_folder", str(ROOT_DIR)),
            defaultextension=".png",
            filetypes=[("PNG image", "*.png"), ("SVG vector image", "*.svg")],
        )
        if not path:
            return

        try:
            self.figure.savefig(path, dpi=200, bbox_inches="tight")
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Save failed", f"Could not save graph: {exc}")
            return

        self.plot_tab.cfg = update_config(save_folder=str(Path(path).parent))
        messagebox.showinfo("Saved", f"Graph saved to:\n{path}")


class LinearTimePlotTab(FileListPlotTab):
    """Voltage vs time and current vs time on linked linear axes.

    Panning/zooming (via the toolbar) re-reads a higher-resolution slice of
    each visible time window directly from the Feather file, so zooming in
    close enough shows every raw row. Clicking a point selects its true row
    index in the Feather file; Trim then permanently removes every row
    before that index from disk (after writing a one-time ".bak" backup).
    """

    MAX_DISPLAY_POINTS = 20_000

    def __init__(self, parent, on_file_trimmed=None):
        self.on_file_trimmed = on_file_trimmed
        self.raw_cache = {}
        self._selection = None
        self._series_artists = []
        self._artist_map = {}
        self._artist_idx = {}
        self._selection_artists = []
        self._ax1 = None
        self._ax2 = None
        self._updating_view = False
        self._pick_handled_this_click = False
        super().__init__(parent)
        self.set_folder(self.cfg.get(self.FEATHER_FOLDER_CONFIG_KEY, str(DEFAULT_FEATHER_DIR)), rescan=True)

    def _build_extra_controls(self, opts):
        ttk.Label(opts, text="Title:").pack(side="left")
        self.title_var = tk.StringVar(value="Linear Time View")
        ttk.Entry(opts, textvariable=self.title_var, width=22).pack(side="left", padx=(4, 12))

        self.selection_var = tk.StringVar(value="No point selected")
        ttk.Label(opts, textvariable=self.selection_var, foreground="#333333").pack(side="left", padx=(0, 8))

        ttk.Button(opts, text="Trim Before Selected Point", command=self._trim_selected).pack(side="left")
        ttk.Button(opts, text="Clear Selection", command=self._clear_selection).pack(side="left", padx=(6, 0))

    def _build_pre_figure_controls(self, parent):
        zoom_row = ttk.LabelFrame(parent, text="Zoom / Pan")
        zoom_row.pack(fill="x", pady=(6, 0))
        ttk.Button(zoom_row, text="Zoom In (+)", command=self._zoom_in).pack(side="left", padx=4, pady=6)
        ttk.Button(zoom_row, text="Zoom Out (−)", command=self._zoom_out).pack(side="left", padx=4, pady=6)
        ttk.Button(zoom_row, text="Reset View", command=self._reset_view).pack(side="left", padx=4, pady=6)
        ttk.Label(
            zoom_row,
            text=(
                "Tip: scroll the mouse wheel over a graph to zoom in/out at the cursor. "
                "Zoom is linked between both plots."
            ),
            foreground="#555555",
        ).pack(side="left", padx=(12, 4))

    def _after_canvas_created(self):
        self.canvas.mpl_connect("button_press_event", self._on_button_press)
        self.canvas.mpl_connect("pick_event", self._on_pick)
        self.canvas.mpl_connect("scroll_event", self._on_scroll_zoom)

    # -- zoom controls -----------------------------------------------------
    def _zoom(self, factor):
        if self._ax1 is None:
            messagebox.showinfo("Nothing plotted", "Plot something first, then zoom.")
            return
        lo, hi = self._ax1.get_xlim()
        mid = (lo + hi) / 2
        half_width = (hi - lo) * factor / 2
        self._ax1.set_xlim(mid - half_width, mid + half_width)
        self.canvas.draw_idle()

    def _zoom_in(self):
        self._zoom(0.5)

    def _zoom_out(self):
        self._zoom(2.0)

    def _reset_view(self):
        if self._ax1 is None or not self._series_artists:
            messagebox.showinfo("Nothing plotted", "Plot something first, then reset the view.")
            return
        t_mins, t_maxs = [], []
        for item, _, _ in self._series_artists:
            raw = self._get_raw(item.path)
            if raw["n"]:
                t_mins.append(raw["t"][0])
                t_maxs.append(raw["t"][-1])
        if t_mins:
            self._ax1.set_xlim(min(t_mins), max(t_maxs))
            self.canvas.draw_idle()

    def _on_scroll_zoom(self, event):
        if self._ax1 is None or event.xdata is None:
            return
        lo, hi = self._ax1.get_xlim()
        width = hi - lo
        if width <= 0:
            return
        scale = 0.8 if event.button == "up" else 1.25
        new_width = width * scale
        relx = (event.xdata - lo) / width
        new_lo = event.xdata - new_width * relx
        new_hi = event.xdata + new_width * (1 - relx)
        self._ax1.set_xlim(new_lo, new_hi)
        self.canvas.draw_idle()

    # -- raw data access / windowed decimation --------------------------------
    def _get_raw(self, path):
        key = str(path)
        if key not in self.raw_cache:
            df = pd.read_feather(path, columns=["time_s", "current_A", "voltage_V"])
            self.raw_cache[key] = {
                "t": df["time_s"].values.astype("float64"),
                "i": df["current_A"].values.astype("float64"),
                "v": df["voltage_V"].values.astype("float64"),
                "n": len(df),
            }
        return self.raw_cache[key]

    def _windowed_view(self, path, xlim):
        raw = self._get_raw(path)
        t_full, n = raw["t"], raw["n"]
        empty = (np.array([], dtype=np.int64), np.array([]), np.array([]), np.array([]))
        if n == 0:
            return empty

        lo_t, hi_t = xlim
        lo = max(0, int(np.searchsorted(t_full, lo_t, side="left")) - 1)
        hi = min(n, int(np.searchsorted(t_full, hi_t, side="right")) + 1)
        count = hi - lo
        if count <= 0:
            return empty

        stride = max(1, int(np.ceil(count / self.MAX_DISPLAY_POINTS)))
        idx = np.arange(lo, hi, stride, dtype=np.int64)
        return idx, t_full[idx], raw["i"][idx], raw["v"][idx]

    # -- plotting --------------------------------------------------------------
    def _style_linear_axes(self, ax, title, ylabel, xlabel=None):
        ax.set_title(title, fontsize=12, fontweight="bold")
        if xlabel:
            ax.set_xlabel(xlabel, fontsize=10)
        ax.set_ylabel(ylabel, fontsize=10)
        ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.6)
        ax.legend(fontsize=9, framealpha=0.8)

    def plot(self):
        enabled_items = [item for item in self.items.values() if item.enabled]
        if not enabled_items:
            messagebox.showwarning("Nothing to plot", "Enable at least one file in the plot list.")
            return

        self._updating_view = True
        try:
            self.figure.clear()
            ax1 = self.figure.add_subplot(2, 1, 1)
            ax2 = self.figure.add_subplot(2, 1, 2, sharex=ax1)

            valid_items, t_mins, t_maxs = [], [], []
            for item in enabled_items:
                raw = self._get_raw(item.path)
                if raw["n"] == 0:
                    continue
                valid_items.append(item)
                t_mins.append(raw["t"][0])
                t_maxs.append(raw["t"][-1])

            if not valid_items:
                messagebox.showwarning("No data", "Selected file(s) contain no rows.")
                return

            xlim = (min(t_mins), max(t_maxs))
            self._series_artists = []
            self._artist_map = {}
            self._artist_idx = {}

            for item in valid_items:
                idx, t, i_arr, v = self._windowed_view(item.path, xlim)
                (line_v,) = ax1.plot(t, v, linewidth=1.2, label=item.legend, color=item.color, picker=5)
                (line_i,) = ax2.plot(t, i_arr, linewidth=1.2, label=item.legend, color=item.color, picker=5)
                self._artist_map[line_v] = item
                self._artist_map[line_i] = item
                self._artist_idx[line_v] = idx
                self._artist_idx[line_i] = idx
                self._series_artists.append((item, line_v, line_i))

            self._style_linear_axes(ax1, self.title_var.get() or "Voltage vs Time", "Voltage (V)")
            self._style_linear_axes(ax2, "Current vs Time", "Current (A)", xlabel="Time (s)")

            self._ax1, self._ax2 = ax1, ax2
            ax1.callbacks.connect("xlim_changed", self._on_xlim_changed)
            ax2.callbacks.connect("xlim_changed", self._on_xlim_changed)

            valid_paths = {str(i.path) for i in valid_items}
            if self._selection is not None and str(self._selection["item"].path) not in valid_paths:
                self._selection = None
            if self._selection is None:
                self.selection_var.set("No point selected")
            self._redraw_selection_marker()

            self.figure.tight_layout()
            self.canvas.draw()
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Plot error", f"Failed to plot: {exc}")
        finally:
            self._updating_view = False

    def _on_xlim_changed(self, ax):
        if self._ax1 is None or self._ax2 is None:
            return
        
        if self._updating_view or not self._series_artists:
            return
        self._updating_view = True

        try:
            xlim = self._ax1.get_xlim()
            for item, line_v, line_i in self._series_artists:
                idx, t, i_arr, v = self._windowed_view(item.path, xlim)
                line_v.set_data(t, v)
                line_i.set_data(t, i_arr)
                self._artist_idx[line_v] = idx
                self._artist_idx[line_i] = idx
            for ax_ in (self._ax1, self._ax2):
                ax_.relim()
                ax_.autoscale_view(scalex=False, scaley=True)
            self.canvas.draw_idle()
        finally:
            self._updating_view = False

    # -- point selection -------------------------------------------------------
    def _on_button_press(self, event):
        self._pick_handled_this_click = False

    def _on_pick(self, event):
        if getattr(self, "_pick_handled_this_click", False):
            return
        item = self._artist_map.get(event.artist)
        idx_arr = self._artist_idx.get(event.artist)
        if item is None or idx_arr is None or not len(event.ind):
            return
        self._pick_handled_this_click = True

        pos = event.ind[0]
        true_idx = int(idx_arr[pos])
        t_val = float(event.artist.get_xdata()[pos])

        self._selection = {"item": item, "index": true_idx, "t": t_val}
        self.selection_var.set(f"Selected: {item.legend} — row {true_idx:,} (t={t_val:.6g} s)")
        self._redraw_selection_marker()
        self.canvas.draw_idle()

    def _redraw_selection_marker(self):
        for artist in self._selection_artists:
            try:
                artist.remove()
            except (ValueError, NotImplementedError):
                pass
        self._selection_artists = []
        if self._selection is None or self._ax1 is None or self._ax2 is None:
            return
        for ax_ in (self._ax1, self._ax2):
            line = ax_.axvline(self._selection["t"], color="black", linestyle="--", linewidth=1, alpha=0.7, zorder=5)
            self._selection_artists.append(line)

    def _clear_selection(self):
        self._selection = None
        self.selection_var.set("No point selected")
        self._redraw_selection_marker()
        self.canvas.draw_idle()

    # -- trim --------------------------------------------------------------
    def _trim_selected(self):
        if self._selection is None:
            messagebox.showwarning("No selection", "Click a point on the graph first to choose a trim point.")
            return

        item = self._selection["item"]
        trim_idx = self._selection["index"]
        path = item.path

        if trim_idx <= 0:
            messagebox.showinfo("Nothing to trim", "The selected point is already the first row.")
            return

        confirm = messagebox.askyesno(
            "Confirm trim",
            f"This will permanently remove the first {trim_idx:,} row(s) from:\n\n{path.name}\n\n"
            f"A backup of the original file will be kept as {path.name}.bak "
            "(if one doesn't already exist).\n\nContinue?",
        )
        if not confirm:
            return

        try:
            removed, kept = trim_feather_file(path, trim_idx)
        except Exception as exc:
            traceback.print_exc()
            messagebox.showerror("Trim failed", f"Could not trim {path.name}: {exc}")
            return

        self.raw_cache.pop(str(path), None)
        if self.on_file_trimmed:
            self.on_file_trimmed(path)

        self._selection = None
        self.selection_var.set("No point selected")
        messagebox.showinfo("Trimmed", f"Removed {removed:,} row(s) from {path.name}. {kept:,} row(s) remain.")
        self.plot()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("THW Plotting Toolkit")
        self.geometry("1200x850")

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True)

        self.linear_tab = LinearTimePlotTab(notebook, on_file_trimmed=self._on_file_trimmed)
        self.plot_tab = PlotTab(notebook)
        self.convert_tab = FeatherConverterTab(notebook, on_converted=self._on_converted)
        self.parquet_tab = ParquetConverterTab(notebook)

        notebook.add(self.convert_tab, text="Convert CSV -> Feather")
        notebook.add(self.linear_tab, text="Linear Time Plot")
        notebook.add(self.plot_tab, text="Plot")
        notebook.add(self.parquet_tab, text="Convert Feather -> Parquet")
        

    def _on_converted(self, out_dir):
        update_config(feather_folder=out_dir)
        self.plot_tab.set_folder(out_dir, rescan=True)
        self.linear_tab.set_folder(out_dir, rescan=True)

    def _on_file_trimmed(self, path):
        """A Feather file was trimmed in place; drop any cached arrays for
        it elsewhere so the next plot re-reads the trimmed data."""
        key = str(path)
        stale = [k for k in self.plot_tab.series_cache if k[0] == key]
        for k in stale:
            del self.plot_tab.series_cache[k]


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
