# THW Plotting Tool

GUI for converting, plotting, and exporting Joulescope data THW measurements. Joulescope captures are converted to Feather files to keep RAM use down.

## Requirements

- Python 3.10 or newer [doesnt work with everything]
- Packages in `requirements.txt`:

```
python -m pip install -r requirements.txt
```

## Running

```
python thw_gui.py
```

## Tabs

1. **Convert CSV -> Feather:** add CSV files (or a whole folder), choose an output folder, and click Convert.
2. **Linear Time Plot:** view voltage and current against linear time, zoom in to the raw samples, and trim the start of the file until the current is steady. Trimming permanently edits the Feather file (a `.bak` backup is made the first time).
3. **Plot:** add Feather files to the plot list, edit legend labels and colors, and click Plot to see voltage vs log(time) with the dV/d(log t) panel.
   - **Smoothing sigma:** width of the Gaussian smoothing, in bins.
   - **Points:** number of logarithmically spaced points kept.
   - **Export CSV...:** saves the plotted data to a CSV.

## Project layout

```text
thw_gui.py                          GUI (run this)
thw_core.py                         Loading, smoothing, derivatives, axis styling
csv_feather_converter/
    csv_to_feather.py               CSV -> Feather conversion and trimming
data_csv/                           Input CSVs 
data_feather/                       Default Feather output folder 
```

Folder choices are remembered in `.thw_gui_config.json`.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
