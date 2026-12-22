"""Check the captured sequence IDs, lifecycle and peer counts without RTI."""
from collections import Counter
import json
from pathlib import Path
import re

print("run mode sent tx no_peer rx observed missing duplicate backlog wake callback")
for run, modes in [("initial", ["hub-callback", "owned-callback", "hub-wait", "owned-wait"]),
                   ("settled", ["hub-wait", "owned-wait"])]:
    folder = Path("evidence") / run
    assert (folder / "run.txt").read_text().splitlines().count("exit 0") == len(modes) * 2
    for mode in modes:
        phases = json.loads((folder / (mode + ".json")).read_text())
        assert [p["phase"] for p in phases] == [
            "publisher-only", "added", "removed", "returned", "local-reader"]
        a, b = [(folder / f"{mode}-{side}.txt").read_text() for side in "AB"]
        for log in (a, b):
            assert not re.search(r"WAITER_ERROR|UNBOUND |NO_OUTPUT ", log)
            assert log.count("WAN ") == 1
        assert not re.search(r"^TX ", b, re.M)
        start = a.index("combined@AlphaSensor|START]")
        assert a.index("INPUT AlphaSensor") < a.index("OUTPUT AlphaSensor") < start
        assert start < a.index("\nCALLBACK") and "CALLBACK BetaSensor" not in a
        if mode.endswith("wait"):
            assert a.index("WAKE AlphaSensor") < a.index("TX AlphaSensor 100 ") < start
        sent, seen = Counter(), Counter()
        handles = {"AlphaSensor": [], "BetaSensor": []}
        backlog = 0
        for phase in phases:
            for name, t in phase["topics"].items():
                local = phase["phase"] == "local-reader" and name == "AlphaSensor"
                assert len(t["readers"]) == 1 + int(local) and len(t["writers"]) == 1
                handles[name].append((set(t["readers"]), t["writers"][0]))
                sent.update((name, i) for i in t["sent"])
                seen.update((name, i) for i in t["seen"])
                backlog += len(set(t["seen"]) - set(t["sent"]))
                if mode.endswith("callback") and not local:
                    assert not t["seen"]
        alpha, beta = handles.values()
        assert all(alpha[0][0] <= r and alpha[0][1] == w for r, w in alpha)
        assert beta[0][0] != beta[1][0] and beta[0][1] != beta[1][1]
        tx = re.findall(r"^TX (\w+) (\d+) peers (\d+)", a, re.M)
        rx = re.findall(r"^RX (\w+) (\d+)", b, re.M)
        unmatched = Counter((n, int(i)) for n, i, count in tx if count == "0")
        assert all(c in ("0", "1") for _, _, c in tx)
        assert Counter((n, int(i)) for n, i in rx) == seen
        assert not seen - sent
        if mode.endswith("wait"):
            assert Counter((n, int(i)) for n, i, _ in tx) == sent
            assert sent - seen == unmatched and not backlog
            if run == "settled":
                assert seen == sent
        else:
            assert Counter((n, int(i)) for n, i, _ in tx) == Counter(
                {k: v for k, v in sent.items() if k[0] == "AlphaSensor"})
        print(run, mode, sum(sent.values()), len(tx), sum(unmatched.values()), len(rx),
              sum(seen.values()), sum((sent - seen).values()), sum(seen.values()) - len(seen),
              backlog, a.count("WAKE "), len(re.findall(r"^CALLBACK", a, re.M)))
