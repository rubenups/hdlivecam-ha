"""Load the standalone camera library without Home Assistant."""

import importlib.util
import pathlib
import sys

_PATH = pathlib.Path(__file__).parents[1] / "custom_components" / "hdlivecam" / "hemeng" / "__init__.py"
if "hemeng" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("hemeng", _PATH, submodule_search_locations=[str(_PATH.parent)])
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["hemeng"] = _module
    _spec.loader.exec_module(_module)
