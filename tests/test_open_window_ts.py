"""RULES.md A7: finalist selection and the 2025 pass rules in backtest/open_window_ts.py."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backtest"))

import bt  # noqa: E402
import open_window as OW  # noqa: E402

_DATA, _OUT = bt.DATA, bt.OUT
import open_window_ts as T  # noqa: E402
import ts_prep  # noqa: E402

TS_DATA = bt.DATA
bt.DATA, bt.OUT = _DATA, _OUT          # importing the runner repoints bt; keep other test files unaffected


def fake(cell, n=100, avg=0.05, total=None, dd=2.0, wo=0.04, sr=0.15, sk=0.0, ku=3.0):
    return {"cell": cell, "n": n, "avg_r": avg, "total_r": avg * n if total is None else total, "max_dd": dd,
            "avg_r_wo_top": wo, "sr_daily": sr, "skew": sk, "kurt": ku, "T": 252}


def res_all(**over):
    out = {}
    for c in OW.cells():
        out[c["id"]] = fake(c, **over.get(c["id"], {}))
    return out


def test_data_points_at_ts_and_sealed_log_is_official():
    assert TS_DATA == ts_prep.DST and TS_DATA != _DATA          # its own folder, never the Schwab data
    assert T.bt.SEALED_LOG == Path(T.bt.__file__).resolve().parent / "out" / "sealed_open.log"


def test_windows_do_not_overlap_and_cells_are_a6():
    assert T.BUILD[1] < T.SEALED[0]
    assert [c["id"] for c in OW.cells()] == ["P01", "P02", "P03", "P04", "O01", "O02", "O03", "O04"]


def test_neighbours_change_one_part():
    res = res_all()
    nb = T.neighbours(res["P01"]["cell"], res)          # P none VW
    assert sorted(nb) == ["O01", "P02", "P03"]


def test_only_p_cells_are_finalists():
    res = res_all()
    fin, _ = T.select(res)
    assert fin and all(k.startswith("P") for k in fin)


def test_drawdown_rule_blocks_finalist():
    res = res_all(P01={"total": 10.0, "dd": 6.0})       # 10 < 2 x 6
    T.select(res)
    assert res["P01"]["dd_ok"] is False and res["P01"]["eligible"] is False


def test_negative_neighbour_median_blocks():
    res = res_all(**{k: {"avg": -0.1, "total": -10} for k in ("O01", "P02", "P03")})
    T.select(res)
    assert res["P01"]["eligible"] is False


def test_few_trades_block():
    res = res_all(P01={"n": 29})
    T.select(res)
    assert res["P01"]["eligible"] is False


def test_pass_needs_beating_matching_o():
    c = OW.cells()
    ok, ch = T.passes(fake(c[0], avg=0.05), fake(c[4], avg=0.06))
    assert ok is False and ch["beats_O"] is False
    ok, ch = T.passes(fake(c[0], avg=0.05), fake(c[4], avg=0.01))
    assert ok is True
    assert T.match_o("P03") == "O03"


def test_pass_fails_on_top_ticker_and_drawdown():
    c = OW.cells()
    assert T.passes(fake(c[0], wo=-0.01), fake(c[4], avg=0.0))[1]["wo_top>0"] is False
    assert T.passes(fake(c[0], total=5.0, dd=3.0), fake(c[4], avg=0.0))[1]["net>=2xDD"] is False


def test_dropped_names_leave_the_candidates(monkeypatch):
    names = [SimpleNamespace(sym=s) for s in ("AAA", "BAD", "BBB")]
    monkeypatch.setattr(bt, "build_candidates", lambda start, end, rows: names)
    monkeypatch.setattr(T, "DROP", {"BAD": "a handful of bars a day"})
    cands, _, dropped = T.candidates(*T.BUILD)
    assert [c.sym for c in cands] == ["AAA", "BBB"] and dropped == 1
