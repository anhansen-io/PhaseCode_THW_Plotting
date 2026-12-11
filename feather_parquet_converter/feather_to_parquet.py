from pathlib import Path
 
import polars as pl
 
 
def feather_to_parquet(feather_path, output_folder, compression="zstd", compression_level=22):
    """
    Converts a single Feather file to a Parquet file in output_folder.
    compression_level: zstd accepts 1-22 (higher = smaller file, slower write).
    Reading speed is barely affected by the level. Returns the path to the
    created Parquet file.
    """
    feather_path = Path(feather_path)
    dest_dir = Path(output_folder)
    dest_dir.mkdir(parents=True, exist_ok=True)
 
    parquet_path = dest_dir / f"{feather_path.stem}.parquet"
    try:
        pl.scan_ipc(feather_path).sink_parquet(
            parquet_path, compression=compression, compression_level=compression_level #type:ignore
        )
    except Exception:
        parquet_path.unlink(missing_ok=True)  # remove partial output
        raise
    return parquet_path
 
 
def parquet_to_feather(parquet_path, output_folder, compression="uncompressed"):
    """
    Converts a single Parquet file to a Feather file in output_folder.
    Returns the path to the created Feather file.
    """
    parquet_path = Path(parquet_path)
    dest_dir = Path(output_folder)
    dest_dir.mkdir(parents=True, exist_ok=True)
 
    feather_path = dest_dir / f"{parquet_path.stem}.feather"
    try:
        pl.scan_parquet(parquet_path).sink_ipc(feather_path, compression=compression)  #type:ignore
    except Exception:
        feather_path.unlink(missing_ok=True)  # remove partial output
        raise
    return feather_path
 
 
def _convert_folder(input_folder, output_folder, pattern, convert_fn, progress_callback=None):
    files = sorted(Path(input_folder).glob(pattern))
    print(f"Found {len(files)} {pattern} files.")
 
    for i, src in enumerate(files, 1):
        try:
            dst = convert_fn(src, output_folder)
            print(f"Converted: {src.name} -> {dst.name}")
        except Exception as e:
            print(f"FAILED: {src.name} ({e})")
        if progress_callback:
            progress_callback(i, len(files), src.name)
 
    print("Done!!!")
 
 
def convert_feather_to_parquet(input_folder, output_folder, progress_callback=None):
    """
    Converts every Feather file in input_folder to a Parquet file in output_folder.
    progress_callback(index, total, filename), if given, is called after each
    file finishes converting.
    """
    _convert_folder(input_folder, output_folder, "*.feather", feather_to_parquet, progress_callback)
 
 
def convert_parquet_to_feather(input_folder, output_folder, progress_callback=None):
    """
    Converts every Parquet file in input_folder to a Feather file in output_folder.
    progress_callback(index, total, filename), if given, is called after each
    file finishes converting.
    """
    _convert_folder(input_folder, output_folder, "*.parquet", parquet_to_feather, progress_callback)
 
 
if __name__ == "__main__":
    feather_folder_path = "./data_feather"
    parquet_folder_path = "./data_parquet"
 
    # feather -> parquet
    convert_feather_to_parquet(feather_folder_path, parquet_folder_path)
 
    # parquet -> feather
    # convert_parquet_to_feather(parquet_folder_path, feather_folder_path)
 