"""Shared openSMILE feature extraction used by TEN and the web demo."""

import math

import opensmile
import numpy as np


def create_smile() -> opensmile.Smile:
    return opensmile.Smile(
        feature_set=opensmile.FeatureSet.eGeMAPSv02,
        feature_level=opensmile.FeatureLevel.Functionals,
    )


def extract_features(
    smile: opensmile.Smile, signal: np.ndarray, sample_rate: int
) -> dict[str, float | None]:
    # The analyzer supplies mono buffers as (samples, 1), while openSMILE
    # expects a mono signal as a one-dimensional array (or channels first).
    if signal.ndim == 2 and signal.shape[1] == 1:
        signal = signal[:, 0]

    result = smile.process_signal(signal, sample_rate)
    if result.empty:
        return {}

    return {
        name: float(value) if math.isfinite(float(value)) else None
        for name, value in result.iloc[0].items()
    }
