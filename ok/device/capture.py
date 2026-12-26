# Compatibility shim for the old ok.device.capture module.
import sys
from ok.device.capture_methods import *
def __getattr__(name):
    if name == "render_full":
        if sys.platform == 'win32':
            from ok.device.capture_methods import bitblt
            return bitblt.render_full
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
