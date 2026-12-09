"""Exercise real bridge HTTP routes without starting DDS."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch


def http_bridge_module():
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("http_test_bridge", root / "server/c2_gw_control.py")
    module = importlib.util.module_from_spec(spec)
    rti = ModuleType("rti")
    rti.connextdds = ModuleType("rti.connextdds")
    rti.rpc = ModuleType("rti.rpc")
    with patch.dict(sys.modules, {"rti": rti, "rti.connextdds": rti.connextdds, "rti.rpc": rti.rpc}), \
            patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    return module
