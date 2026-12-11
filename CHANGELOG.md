# Changelog

## Things I want to Add

Subtraction comparision
Virutal environemnt

## 2026-11-05 / 2025-11-06

### Added
- Added `changelog`.
- "Export CSV..." button on the Plot tab (`thw_gui.py` -> `PlotTab._open_exporter`). It writes every series into a single CSV, with 4 columns per series (time, voltage, derivative time, dV/d(log t)), the series name above each block, and a save-location dialog.
- "Points" spinbox on the Plot tab to set the number of log-spaced bins used when loading data. It applies to the plot, the Graph Inspector, and the CSV export. (Note: the number of points is usually slightly less than the set number).

### Changed
- Removed hardcoded system paths from the configuration file (`.thw_gui_config.json`).
- Updated `load_config()` to use absolute runtime system paths from the script's `ROOT_DIR` and `save_config()` to convert absolute paths back into project-relative paths.
- Renamed `csv-feather-converter/` to `csv_feather_converter/` and made it a proper Python package, so it imports directly.
- Renamed `thw_plotting_main.py` to `thw_core.py`.
- `load_file()` and `smooth()` in `thw_core.py` now take an `n_bins` argument, and `PlotTab._get_series()` includes it so changing it reloads the data.
- Changed the title font weight from `demibold` to `bold`to silence errors.
- `DEFAULT_SIGMA` is now 10, and `DEFAULT_POINTS` is 1000 (adjusted to avoid smushing data).

### Removed
- Removed the `plots` directory containing outdated plotting test scripts.
- Removed unused `get_colour_sets()` and `align()` (and the `matplotlib.cm` import) from `thw_core.py`.

### Fixed
- Used explicit `np.float32` type instead of the default string literal to satisfy the static type checker in `csv_to_feather` -> `convert_file`.
- Added a `None` guard for `_ax1`/`_ax2` in `thw_gui.py` -> `LinearTimePlotTab._on_xlim_changed` to resolve static type checker warnings.
- `downsample()` in `thw_core.py` now returns early on empty input instead of raising an IndexError.

## 2026-11-09

### Added
- Export CSV now writes a one-line note at the top of the file describing the processing applied: Gaussian smoothing sigma (in bins), the maximum number of log-spaced bins (the Points setting), and how the derivative is calculated.

### Changed
- `DEFAULT_SIGMA` is now 10, and `DEFAULT_POINTS` is 1000 (adjusted to avoid smushing data).

### Removed
- Removed extra data files so the file could be exported quicker.



## 2026-11-23

### Added
- `setup.bat` and `run.bat` files
- Updated `README.md` to include .bat files.



## 2026-11-29

Added in another tab that helps me convert feather files to parquet files for long term storage.