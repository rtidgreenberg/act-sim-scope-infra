"""Run inside the isolated Connext container via run.sh."""
import os
from pathlib import Path
import signal
from statistics import median
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

sys.path.insert(0, "example/scripts/monitors")
from rtps_delivery import submessages


@contextmanager
def service(args, log, **kwargs):
    with log.open("w") as stream, subprocess.Popen(
            args, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True, **kwargs) as proc:
        try:
            yield
            if proc.poll() is not None:
                raise RuntimeError(f"{args[0]} exited early")
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGINT)
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise


def measure(trace, output):
    expected = {}
    for line in output.splitlines():
        if line.startswith("WIRE "):
            _, guid, seq, mode = line.split()
            expected[guid.lower().replace(":", ""), int(seq)] = int(mode)
    packets = subprocess.check_output([
        "tshark", "-r", trace, "-Y", "udp", "-T", "fields", "-e", "udp.payload"
    ], text=True)
    sizes = [[], [], []]
    payloads = set()
    for row in packets.splitlines():
        packet = bytes.fromhex(row.replace(":", ""))
        if len(packet) < 20 or not packet.startswith(b"RTPS"):
            continue
        for item in submessages(packet):
            key = item.get("writer_guid"), item.get("sequence")
            if "payload" not in item or key not in expected:
                continue
            mode = expected.pop(key)
            payloads.add(item["payload"])
            sizes[mode].append(len(packet))
    if expected or len(payloads) != 1 or any(len(group) != 10 for group in sizes):
        raise RuntimeError(f"invalid A/B capture: missing={expected}, sizes={sizes}, payloads={len(payloads)}")
    print(f"UDP payload bytes plain/related/explicit: {sizes}")
    print("Median deltas:", [median(group) - median(sizes[0]) for group in sizes[1:]])


def run(tmp):
    trace = tmp / "probe.pcapng"
    rs = Path(os.environ["NDDSHOME"]) / "bin/rtiroutingservice"
    qos = Path("spikes/serialized_wan_envelope/qos.xml").resolve()
    with service([rs, "-cfgFile", "spikes/sample_identity/native.xml",
                  "-cfgName", "IdentityControl", "-verbosity", "WARN"],
                 tmp / "rs.log", env=dict(os.environ, NDDS_QOS_PROFILES=str(qos))), \
            service(["dumpcap", "-i", "lo", "-f", "udp portrange 27900-28149",
                     "-a", "duration:100", "-w", trace], tmp / "capture.log"):
        for _ in range(100):
            if trace.exists():
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("capture not ready")
        probe = subprocess.run([sys.argv[1]], text=True, stdout=subprocess.PIPE, timeout=90)
        print(probe.stdout, end="", flush=True)
        probe.check_returncode()
        time.sleep(0.3)
    measure(trace, probe.stdout)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        work = Path(directory)
        try:
            run(work)
        finally:
            for path in work.glob("*.log"):
                print(path.read_text()[-1400:], file=sys.stderr)
