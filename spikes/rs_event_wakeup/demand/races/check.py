"""Summarize observations without assuming fixed discovery timing."""
import ast
from pathlib import Path

for run in ("race", "long"):
    root = Path(__file__).parent / run
    lines = (root / "app.txt").read_text().splitlines()
    assert lines[-2:] == ["exit 0", "exit 0"]
    a = (root / "A.txt").read_text().splitlines()
    b = (root / "B.txt").read_text().splitlines()
    assert a.index("HOLD 1 1") < a.index("CACHE 1 2") < a.index("RELEASE 1")
    assert "ERASE 2" in a
    assert [s for s in b if s.startswith("WRITE ")][:3] == [
        "WRITE 1 1", "WRITE 1 2", "WRITE 1 1"]
    print(run, lines[:5])
    for pause in (0, 5, 20, 80):
        cycles = [list(map(int, s.split()[3:])) for s in lines if s.startswith(f"cycle {pause} ")]
        reads = [ast.literal_eval(s.split(" ", 1)[1]) for s in lines if s.startswith(f"gap-{pause}-")]
        assert len(cycles) == len(reads) == 5
        print(pause, "zero/request/done", [sum(c) for c in zip(*cycles)],
              "latest only", reads.count([(1, 2)]), "empty", reads.count([]))
