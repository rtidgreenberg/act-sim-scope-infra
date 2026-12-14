# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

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
