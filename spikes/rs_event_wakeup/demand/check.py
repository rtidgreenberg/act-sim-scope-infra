"""Check the recorded observations. Run without the RTI SDK."""
import ast
from pathlib import Path

root = Path(__file__).parent / "evidence"
closed = "topic = 'Request'"
opened = closed + " OR topic = 'ProbeState' OR topic = 'Done'"
for order in ("publisher", "reader", "cold", "stale", "filter"):
    def lines(name):
        return (root / order / (name + ".txt")).read_text().splitlines()

    a, b, app = map(lines, ("A", "B", "app"))
    assert app[-2:] == ["exit 0", "exit 0"]
    data = {k: ast.literal_eval(v) for k, v in (line.split(" ", 1) for line in app[:-2])}
    assert [s for s in a if s.startswith("MATCH")] == ["MATCH 0 FILTER " + closed]
    assert [s for s in b if s.startswith("MATCH")] == [
        f"MATCH {n} FILTER {opened if n else closed}" for n in (0, 1, 2, 1, 0, 1, 0)]
    for log in (a, b):
        for prefix in ("OUTPUT ", "WAN "):
            assert sum(line.startswith(prefix) for line in log) == 1
    assert not any(s.startswith("RX ProbeState") for s in a)
    assert not any(s.startswith("TX ProbeState") for s in b)
    assert a.count("CACHE 1 1") == 1
    assert a.index("CACHE 1 3") < a.index("ERASE 2")
    if order == "cold":
        assert a[a.index("CACHE 1 1")+1] == "TX ProbeState peers 0"
    assert data["live"] == [(2, 1)] and data["revive"] == [(2, 2)]
    if order == "filter":
        assert data["first"] == data["rejoin"] == [] and "RX Request" not in a
    else:
        assert data["first"] == [(1, 1)]
        assert sorted(data["remaining"]) == [(1, 1), (2, 1)]
        assert b.count("RX Done") == 2
        if order == "stale":
            assert (2, 1) in data["rejoin"]
        else:
            assert "PURGE 2" in b and data["rejoin"] == [(1, 3)]
    print(order, "first", data["first"], "rejoin", data["rejoin"])
