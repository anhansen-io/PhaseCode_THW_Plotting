import numpy as np

import shutil
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.feather as feather

def trim_feather_file(path, keep_from_index, make_backup=True):
    """
    Overwrites the Feather file at `path`, keeping only rows from
    `keep_from_index` onward (rows before it are permanently discarded).
    The remaining rows' time_s column is rebased by subtracting its first
    (new) value from every row, so the trimmed data starts at t=0 while
    keeping the original sample spacing.

    If make_backup is True and no backup exists yet, the original file is
    copied to "<path>.bak" first so the trim can be undone by hand.

    Returns (rows_removed, rows_kept).
    """
    path = Path(path)
    df = pd.read_feather(path)
    n = len(df)
    keep_from_index = max(0, min(int(keep_from_index), n))

    if make_backup:
        backup_path = path.with_name(path.name + ".bak")
        if not backup_path.exists():
            shutil.copy2(path, backup_path)

    trimmed = df.iloc[keep_from_index:].reset_index(drop=True)
    if "time_s" in trimmed.columns and len(trimmed):
        trimmed["time_s"] = trimmed["time_s"] - trimmed["time_s"].iloc[0]

    table = pa.Table.from_pandas(trimmed, preserve_index=False)
    feather.write_feather(table, path)
    return keep_from_index, len(trimmed)


def convert_file(csv_path, output_folder, dtype=np.float32):
    """
    Converts a single CSV file to a Feather file in output_folder.
    Numeric columns are downcast to `dtype` to keep peak memory down on
    large (multi-GB) joulescope captures. Returns the path to the
    created Feather file.
    """
    csv_path = Path(csv_path)
    dest_dir = Path(output_folder)
    dest_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_csv(csv_path)
    numeric_cols = df.select_dtypes(include=["float64", "int64"]).columns
    if len(numeric_cols):
        df[numeric_cols] = df[numeric_cols].astype(dtype)

    feather_path = dest_dir / f"{csv_path.stem}.feather"
    table = pa.Table.from_pandas(df, preserve_index=False)
    feather.write_feather(table, feather_path)
    return feather_path


def convert_csv_to_feather(input_folder, output_folder, progress_callback=None):
    """
    Converts every CSV file in input_folder to a Feather file in output_folder.
    progress_callback(index, total, filename), if given, is called after each
    file finishes converting.
    """
    src_dir = Path(input_folder)
    csv_files = list(src_dir.glob("*.csv"))
    print(f"Found {len(csv_files)} CSV files.")

    for i, csv_path in enumerate(csv_files, 1):
        feather_path = convert_file(csv_path, output_folder)
        print(f"Converted: {csv_path.name} -> {feather_path.name}")
        if progress_callback:
            progress_callback(i, len(csv_files), csv_path.name)

    print("Done!!!")


if __name__ == "__main__":
    csv_folder_path = "./data_csv"
    feather_folder_path = "./data_feather"
    convert_csv_to_feather(csv_folder_path, feather_folder_path)
