"""Check the retained observation, including the expected first-reader failure."""
import ast
from pathlib import Path

for case in ("warm", "cold"):
    root = Path(__file__).parent / "evidence"
    a, b, driver = [(root / (case + suffix + ".txt")).read_text().splitlines()
                    for suffix in ("-A", "-B", "")]
    assert driver[-2:] == ["exit 0", "exit 0"]
    seen = [ast.literal_eval(line[5:]) for line in driver if line.startswith("seen ")]
    assert seen[1:] == [list(range(100, 228)), list(range(10)), [], [1]]
    assert not any(line.startswith(("WAKE ", "UNBOUND ")) for line in a+b)
    assert not any(line.startswith("TX ") for line in b)
    assert not any(line.startswith("RX ") for line in a)
    for log in (a,b):
        assert sum(line.startswith("WAN ") for line in log) == 1
    for name in ("AlphaEvent", "BetaPeriodic", "LateJoinState", "GapState"):
        assert a.index("START "+name) < a.index("CALLBACK "+name)
    assert b.index("NO_OUTPUT LateJoinState") < next(
        i for i,line in enumerate(b) if line.startswith("OUTPUT LateJoinState "))
    assert "RX GapState 1 readers 0" in b
    if case == "cold":
        assert "TX AlphaEvent 0 peers 0" in a
    print(case, "verified including first-reader miss")
