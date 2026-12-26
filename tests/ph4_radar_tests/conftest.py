"""Make ph4_radar importable without installing it."""

import os
import sys

_PKG = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ph4_radar"))
if _PKG not in sys.path:
    sys.path.insert(0, _PKG)
