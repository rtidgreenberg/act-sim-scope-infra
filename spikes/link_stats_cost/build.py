"""Prepare and build one private benchmark variant inside the Connext image."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

root = Path("/workspace")
work = Path("/work")
src = work / "src"
home = Path(os.environ["NDDSHOME"])
variant = sys.argv[1]
assert variant in ("selected", "full")
for path in ("router", "harness_v2/datamodel"):
    shutil.copytree(root / path, src / path, ignore=shutil.ignore_patterns("build", "__pycache__"))


def insert(file, anchor, before="", after=""):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise ValueError(f"{path}: expected one {anchor!r}")
    expanded = before + anchor + after
    if protocol_fields and expanded in text:
        if variant == "selected":
            path.write_text(text.replace(expanded, anchor))
    elif not protocol_fields:
        path.write_text(text.replace(anchor, expanded))
    else:
        raise ValueError(f"{path}: production protocol mapping differs for {anchor!r}")


collector = "router/src/core/LinkStatsCollector.cxx"
protocol_fields = False
insert(collector, '#include "LinkStatsCollector.hpp"', after="\n#include <cstdio>")
insert(collector, "\n}\n\n} // namespace router", before="""
    const auto end = std::chrono::steady_clock::now();
    std::fprintf(stderr, "BENCH_TICK %lld %lld\\n",
        static_cast<long long>(std::chrono::duration_cast<std::chrono::nanoseconds>(
            end.time_since_epoch()).count()),
        static_cast<long long>(std::chrono::duration_cast<std::chrono::nanoseconds>(
            end - now).count()));
""")
idl = "harness_v2/datamodel/ActTypes.idl"
inventory = {}
protocol_fields = True
if "struct ReaderProtocolSnapshot {" in (src / idl).read_text():
    header = (home / "include/ndds/hpp/rti/core/status/Status.hpp").read_text()
    for role, count in (("Writer", 30), ("Reader", 25)):
        name = f"Data{role}ProtocolStatus"
        body = header.split(f"class OMG_DDS_API {name} :", 1)[1].split("\n};", 1)[0]
        getters = re.findall(r"^    ([\w:]+) (\w+)\(\) const$", body, re.M)
        assert len(getters) == count, (role, getters)
        members, assignments = {}, []
        for kind, field in getters:
            expr = f"st.{field}()"
            outputs = [(field, "int64", expr)]
            if kind == "EventCount64":
                outputs = [(field, "int64", expr + ".total()"),
                           (field + "_change", "int64", expr + ".change()")]
            elif kind.endswith("SequenceNumber"):
                outputs = [(field, "int64", expr + ".value()")]
            elif kind.endswith("InstanceHandle"):
                outputs = [(field, "string<128>", f"wan_handle_key({expr})")]
            elif kind not in ("int32_t", "int64_t"):
                raise ValueError((field, kind))
            for key, wire_type, value in outputs:
                members[key] = wire_type
                assignments.append(f"        d.protocol.{key} = {value};")
        snapshot = role + "ProtocolSnapshot"
        inventory[role.lower()] = list(members)
        for block in ("struct " + snapshot + " {\n" +
                      "".join(f"    {t} {k};\n" for k, t in members.items()) + "};\n\n",
                      f"    sequence<{snapshot}, 1> {role.lower()}_protocol;\n"):
            path = src / idl
            text = path.read_text()
            assert text.count(block) == 1
            if variant == "selected":
                path.write_text(text.replace(block, ""))
        sink = "router/src/core/WanLinkDeltas.hpp"
        insert(sink, f"struct {role}LinkDeltas {{", after=f"\n    {snapshot} protocol;")
        insert("router/src/core/WanStatsPoll.hpp", f"        {role}LinkDeltas d;",
               after="\n" + "\n".join(assignments))
        insert(collector, f'        stats.direction = "{role.lower()}";',
               after=f"\n        stats.{role.lower()}_protocol.push_back(d.protocol);")
(work / "fields.json").write_text(json.dumps(inventory if variant == "full" else {}))
subprocess.run([home / "bin/rtiddsgen", "-convertToXml", "-d", work, src / idl], check=True)
subprocess.run(["cmake", "-S", src / "router", "-B", work / "build",
                "-DBUILD_ROUTING_SERVICE_VARIANT=ON", "-DCONNEXTDDS_ARCH=x64Linux4gcc8.5.0",
                "-DFETCHCONTENT_SOURCE_DIR_YAML-CPP=/workspace/router/build/_deps/yaml-cpp-src"], check=True)
subprocess.run(["cmake", "--build", work / "build", "--target", "act_gateway_processor",
                "act_rs_config", "-j4"], check=True)
