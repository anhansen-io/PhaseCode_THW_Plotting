import numpy as np
import pandas as pd
import matplotlib.ticker as ticker
from scipy.ndimage import gaussian_filter1d


def load_file(filepath, sigma=30, n_bins=10000):
    dtype_map = {
        'time_s': 'float32',
        'current_A': 'float32',
        'voltage_V': 'float32',
    }
    df = pd.read_feather(filepath, columns=list(dtype_map.keys()))
    df = df.astype(dtype_map)
    t, v = df['time_s'].values, df['voltage_V'].values
    return smooth(t, v, sigma=sigma, n_bins=n_bins)


def downsample(t: np.ndarray, v: np.ndarray, n_bins: int = 10_000) -> tuple:
    mask = t > 0
    t, v = t[mask], v[mask]
    if len(t) == 0:
        return t, v
    edges = np.logspace(np.log10(t[0]), np.log10(t[-1]), n_bins + 1)
    idx = np.searchsorted(t, edges)
    t_out, v_out = [], []
    for lo, hi in zip(idx[:-1], idx[1:]):
        if hi > lo:
            t_out.append(t[lo:hi].mean())
            v_out.append(v[lo:hi].mean())
    return np.array(t_out), np.array(v_out)


def smooth(t, v, sigma=30, n_bins=10000):
    t_down, v_down = downsample(t, v, n_bins=n_bins)
    v_smooth = gaussian_filter1d(v_down, sigma=sigma)
    return t_down, v_smooth


def style_thw_axes(ax, title, xlabel='Time (s)', ylabel='Voltage (V)', minor_labels=False):
    """Setting the style for the plots - Claude's work"""
    ax.set_xscale('log')
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, _: f'{x:g}'))
    if minor_labels:
        ax.xaxis.set_minor_formatter(ticker.FuncFormatter(lambda x, _: f'{x:g}'))
    else:
        ax.xaxis.set_minor_formatter(ticker.NullFormatter())
    ax.set_xlabel(xlabel, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.set_title(title, fontsize=12, fontweight='bold')
    ax.grid(True, which='both', linestyle='--', linewidth=0.5, alpha=0.6)
    ax.legend(fontsize=9, framealpha=0.8)


def derivatives(t, v):
    """Derivative of voltage w.r.t. log10(time)."""
    log_t = np.log10(t)
    dv_dlogt = np.gradient(v, log_t)
    return log_t, dv_dlogt


def thermal_conductivity():
    """Placeholder"""
    pass
