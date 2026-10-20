"""small helpers shared by the modules: JSON-safe values (numpy, NaN, paths) and file-name slugs"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np


def clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return clean(o.item())
    if isinstance(o, Path):
        return str(o)
    return o


def jsonable(o):
    return json.loads(json.dumps(clean(o), default=str))


def slug(s, n=28):
    s = re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")
    return (s or "part")[:n]
