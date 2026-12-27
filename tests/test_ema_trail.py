"""Second exit set "EMA-trail" and the thin-history rule for rarely traded class shares.

The EMA-trail exits are gap_and_go.simulate_exits(mode="ema_trail") (tests/test_grid.py tests ema_trail itself); these
tests check the wrapper: the stop pick, the alert block, score_eod's EMA-trail rows on hand-built bars
with a warmed-up EMA, the two-set EOD line, per-set kill rules and alerts.csv back-compat. No network.
"""
import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import config as C
import scanner_b
import score_eod
import universe
from helpers import DAY, bars, flat_session, ts

PRIOR = dt.date(2026, 10, 20)        # the session before DAY (Wed 2026-10-21)
PRE = [(f"{h:02d}:{m:02d}", 100.0, 100.0, 99.5, 100.0, 1000) for h, m in
       ((9, 30), (9, 35), (9, 40), (9, 45), (9, 50), (9, 55), (10, 0))]   # signal bar = 10:00, close 100
A1 = ("10:05", 100.0, 100.5, 99.8, 100.2, 1000)                          # entry bar: opens at 100.0


def day_frame(after, prior_price=100.0, warm=True, day=DAY, prior=None):
    """Prior session flat at prior_price (EMA warm-up; 100 = the EMA starts at 100) + the day's bars.
    prior: an explicit prior-session frame instead (e.g. an early close with after-hours junk)."""
    today = bars(day, PRE + list(after))
    if prior is not None:
        return pd.concat([prior, today])
    return pd.concat([flat_session(PRIOR, price=prior_price), today]) if warm else today


def alert(**kw):
    a = {"date": DAY.isoformat(), "symbol": "AAA", "alert_time": "10:05", "signal_bar": ts(DAY, "10:00").isoformat(),
         "price": 100.0, "stop": 99.5 * 0.99, "lod": 99.5, "pm_high": 99.5, "ema_stop": 98.0, "ema_shares": 100,
         "n_today": 1, "over_daily_cap": False, "news": []}
    a.update(kw)
    return a


def pm(after, **kw):
    return score_eod.score_alert_ema(alert(**kw), day_frame(after), draws=5)


def reasons(row):
    return [e.split(" ")[1] for e in row["exits"].split("; ")]


class TestStopPick(unittest.TestCase):
    def test_pmh_lower(self):
        lv = scanner_b.ema_trail_levels(110.0, lod=105.0, pmh=100.0)
        self.assertAlmostEqual(lv["ema_stop"], 99.0)                     # 100 * 0.99
        self.assertAlmostEqual(lv["ema_R"], 11.0)
        self.assertAlmostEqual(lv["ema_level_1R"], 121.0)
        self.assertAlmostEqual(lv["ema_level_2R"], 132.0)

    def test_lod_lower(self):
        lv = scanner_b.ema_trail_levels(110.0, lod=100.0, pmh=105.0)
        self.assertAlmostEqual(lv["ema_stop"], 99.0)
        self.assertAlmostEqual(lv["ema_R"], 11.0)

    def test_size_same_rule_on_this_R(self):
        lv = scanner_b.ema_trail_levels(110.0, lod=100.0, pmh=105.0)
        # 1% of $100,000 = $1,000 risk, 10% = $10,000 position: min(floor(1,000 / 11), floor(10,000 / 110)) = min(90, 90)
        self.assertEqual(C.REFERENCE_ACCOUNT_USD, 100_000)
        self.assertEqual(lv["ema_shares"], 90)
        self.assertAlmostEqual(lv["ema_risk_usd"], 990.0)
        lv = scanner_b.ema_trail_levels(50.0, lod=49.0, pmh=60.0)        # R 1.49: the 10% cap binds
        self.assertEqual(lv["ema_shares"], min(int(1000 // (50 - 49 * 0.99)), 200))

    def test_old_alert_without_pm_stop_is_rebuilt(self):
        a = alert(lod=99.5, pm_high=99.0)
        del a["ema_stop"]
        self.assertAlmostEqual(score_eod.ema_trail_stop(a), 99.0 * 0.99)
        a = alert(lod=None, pm_high=99.0)
        del a["ema_stop"]
        self.assertTrue(score_eod.score_alert_ema(a, day_frame([A1]))["status"].startswith("no_ema_trail_stop"))


class TestEmaTrailExits(unittest.TestCase):
    """stop 98, entry 100.0, R 2.0: +1R 102, +2R 104. Slippage 0.05% on market exits."""

    def test_both_partials_then_ema_trail(self):
        r = pm([A1, ("10:10", 100.2, 102.1, 100.0, 102.0, 1), ("10:15", 102.0, 104.2, 101.9, 104.0, 1),
                ("10:20", 104.0, 104.1, 100.0, 100.3, 1),             # closes below the 21-EMA (~100.5)
                ("10:25", 100.4, 100.6, 100.2, 100.5, 1)])            # last third out at this open
        self.assertEqual(r["status"], "ok")
        self.assertEqual(reasons(r), ["target_1", "target_2", "ema_trail"])
        self.assertIn("10:25 ema_trail 0.33@100.35", r["exits"])     # 100.4 * (1 - 0.0005)
        self.assertAlmostEqual(r["r_gross"], round((2 + 4 + 0.4) / 3 / 2, 3))
        self.assertEqual(r["entry"], 100.0)
        self.assertEqual(r["R"], 2.0)
        self.assertEqual(r["ema_warmup_sessions"], 1)
        self.assertEqual(r["rule_set"], "EMA-trail")

    def test_stop_before_first_target(self):
        r = pm([A1, ("10:10", 100.1, 100.3, 97.5, 97.8, 1)])
        self.assertEqual(reasons(r), ["stop"])
        self.assertAlmostEqual(r["r_gross"], -1.0)
        self.assertFalse(r["ambiguous"])

    def test_stop_between_targets_is_the_original_stop(self):
        r = pm([A1, ("10:10", 100.2, 102.1, 100.0, 102.0, 1), ("10:15", 102.0, 102.5, 97.0, 97.5, 1)])
        self.assertEqual(reasons(r), ["target_1", "stop"])
        self.assertIn("10:15 stop 0.67@97.95", r["exits"])           # 98.0 (not break-even) slipped
        self.assertAlmostEqual(r["r_gross"], round((1 / 3 * 2 + 2 / 3 * -2) / 2, 3))

    def test_ema_leg_sells_on_a_close_below_the_ema_before_1R(self):
        # the 21-EMA leg is live from entry, not only after +2R
        r = pm([A1, ("10:10", 100.2, 100.3, 99.4, 99.5, 1), ("10:15", 99.6, 99.8, 99.5, 99.7, 1),
                ("10:20", 99.7, 99.8, 97.0, 97.5, 1)])
        self.assertEqual(reasons(r), ["ema_trail", "stop"])
        self.assertIn("10:15 ema_trail 0.33@99.55", r["exits"])

    def test_flat_at_1551(self):
        rows, t = [], dt.datetime(2026, 10, 21, 10, 5)
        while t.time() < dt.time(16, 0):
            rows.append((t.strftime("%H:%M"), 100.5, 100.6, 100.4, 100.5, 1))
            t += dt.timedelta(minutes=5)
        r = pm(rows)
        self.assertEqual(reasons(r), ["force_close"])
        self.assertEqual(r["exit_time"], "15:50")
        self.assertIn("15:50 force_close 1.00@100.45", r["exits"])  # the 15:50 bar's open, slipped

    def test_same_bar_stop_and_target_is_a_stop_flagged_ambiguous(self):
        r = pm([("10:05", 100.0, 102.5, 97.5, 101.0, 1)])
        self.assertEqual(reasons(r), ["stop"])
        self.assertTrue(r["ambiguous"])

    def test_warm_up_changes_the_exit(self):
        # prior session at 110: the warmed EMA (~105) sits above today's closes, so the EMA leg fires at
        # the 10:10 open; with no prior session the EMA starts at today's 100 and never fires
        after = [A1, ("10:10", 100.2, 100.4, 100.0, 100.3, 1)]
        warm = score_eod.score_alert_ema(alert(), day_frame(after, prior_price=110.0), draws=5)
        cold = score_eod.score_alert_ema(alert(), day_frame(after, warm=False), draws=5)
        self.assertEqual(reasons(warm), ["ema_trail", "end_of_data"])
        self.assertIn("10:10 ema_trail 0.33@100.15", warm["exits"])
        self.assertEqual(warm["ema_warmup_sessions"], 1)
        self.assertEqual(reasons(cold), ["end_of_data"])
        self.assertEqual(cold["ema_warmup_sessions"], 0)

    def test_early_close_day_flat_at_1251(self):
        day = dt.date(2026, 11, 27)                                    # NYSE early close 13:00
        rows, t = [], dt.datetime(2026, 11, 27, 10, 5)
        while t.time() < dt.time(13, 0):
            rows.append((t.strftime("%H:%M"), 100.5, 100.6, 100.4, 100.5, 1))
            t += dt.timedelta(minutes=5)
        prior = flat_session(dt.date(2026, 11, 25), price=100.0)
        r = score_eod.score_alert_ema(alert(date=day.isoformat(), signal_bar=ts(day, "10:00").isoformat()),
                                     day_frame(rows, day=day, prior=prior), draws=5)
        self.assertEqual(reasons(r), ["force_close"])
        self.assertIn("12:50 force_close 1.00@100.45", r["exits"])

    def test_early_close_prior_session_cut_at_1300_in_the_warm_up(self):
        day = dt.date(2026, 11, 30)                                    # prior session 11-27 closed at 13:00
        junk = pd.concat([flat_session(dt.date(2026, 11, 27), end="13:00", price=100.0),
                          flat_session(dt.date(2026, 11, 27), start="13:00", end="16:00", price=200.0)])
        after = [("10:05", 100.0, 100.5, 99.8, 100.2, 1), ("10:10", 100.2, 100.4, 100.0, 100.3, 1)]
        r = score_eod.score_alert_ema(alert(date=day.isoformat(), signal_bar=ts(day, "10:00").isoformat()),
                                     day_frame(after, day=day, prior=junk), draws=5)
        self.assertEqual(reasons(r), ["end_of_data"])                 # after-13:00 bars at 200 not in the EMA
        self.assertEqual(r["ema_warmup_sessions"], 1)

    def test_ema_trail_error_never_voids_swing_trail(self):
        with mock.patch.object(score_eod, "score_alert_ema", side_effect=ValueError("x")):
            rows = score_eod.score_day(DAY, [alert()], lambda s, a, b: day_frame([A1]))
        self.assertEqual([(r["rule_set"], r["status"]) for r in rows],
                         [("swing-trail", "ok"), ("EMA-trail", "data_error (ValueError)")])

    def test_score_day_passes_the_warm_up_bars_to_ema_trail(self):
        # through score_day, the prior session at 110 must reach the EMA
        after = [A1, ("10:10", 100.2, 100.4, 100.0, 100.3, 1)]
        rows = score_eod.score_day(DAY, [alert()], lambda s, a, b: day_frame(after, prior_price=110.0))
        pm = rows[1]
        self.assertEqual(pm["rule_set"], "EMA-trail")
        self.assertEqual(pm["ema_warmup_sessions"], 1)
        self.assertEqual(reasons(pm), ["ema_trail", "end_of_data"])   # cold EMA would give end_of_data only

    def test_score_day_rows_both_sets_swing_trail_first(self):
        fetched = []

        def fetch(sym, a, b):
            fetched.append(a)
            return day_frame([A1, ("10:10", 100.1, 100.3, 97.5, 97.8, 1)])
        rows = score_eod.score_day(DAY, [alert(symbol="AAA"), alert(symbol="BBB")], fetch)
        self.assertEqual([(r["symbol"], r["rule_set"]) for r in rows],
                         [("AAA", "swing-trail"), ("BBB", "swing-trail"), ("AAA", "EMA-trail"), ("BBB", "EMA-trail")])
        self.assertEqual(fetched[0].date(), DAY - dt.timedelta(days=C.EMA_TRAIL_EMA_WARMUP_CALENDAR_DAYS))
        self.assertAlmostEqual(rows[2]["stop"], 98.0)
        self.assertEqual(rows[2]["shares"], 100)


class TestAlertText(unittest.TestCase):
    def alert(self):
        a = {"symbol": "X", "alert_time": "10:05", "n_today": 1, "price": 110.0, "stop": 99.0, "lod": 100.0, "R": 11.0,
             "level_0_75R": 118.25, "level_1R": 121.0, "shares": 90, "position_usd": 9900, "risk_usd": 990,
             "gap_pct": 4.0, "rvol": 2.5, "pm_high": 105.0, "hod_before": 109.0, "over_daily_cap": False,
             "news": [], "info": []}
        a.update(scanner_b.ema_trail_levels(110.0, lod=100.0, pmh=105.0))
        return a

    def test_block_sits_between_swing_trail_exits_and_the_context(self):
        lines = scanner_b.alert_text(self.alert()).split("\n")
        i = lines.index("🎯 <b>EMA-trail exits</b>")
        self.assertGreater(i, lines.index("🎯 <b>Swing-trail exits</b>"))
        self.assertEqual(lines[i + 1:i + 4], ["⅓ at $121.00 (+1R)", "⅓ at $132.00 (+2R)", "⅓ trails the 21-EMA"])
        self.assertEqual(lines[-1], "<i>Gap and go alert #1 · 10:05 ET · no order placed</i>")

    def test_full_text_literal(self):
        # the whole alert written out. The ticker leads line 1; the setup's name is only in the footer. Both exit
        # sets have the same stop here, so there is no second stop/size line.
        self.assertEqual(scanner_b.alert_text(self.alert()),
                         "🟢 <b>X</b>  BUY ~$110.00\n"
                         "🛑 Stop $99.00  (LOD $100.00 −1%)  ·  1R $11.00\n"
                         "📦 45 sh $5K (risk $495)  ·  90 sh $10K (risk $990)\n"
                         "\n"
                         "🎯 <b>Swing-trail exits</b>\n"
                         "⅓ at $118.25 (0.75R)\n"
                         "stop → breakeven at $121.00 (1R)\n"
                         "\n"
                         "🎯 <b>EMA-trail exits</b>\n"
                         "⅓ at $121.00 (+1R)\n"
                         "⅓ at $132.00 (+2R)\n"
                         "⅓ trails the 21-EMA\n"
                         "\n"
                         "📊 Gap +4.0%  ·  RVOL 2.5×\n"
                         "PMH 105.00  ·  HOD 109.00\n"
                         "<i>Gap and go alert #1 · 10:05 ET · no order placed</i>")

    def test_size_lines_use_each_sets_own_R(self):
        # PMH below LOD gives ema_R != R, so a swap of R/ema_R fails here
        a = self.alert()
        a.update(scanner_b.ema_trail_levels(110.0, lod=100.0, pmh=95.0))
        lines = scanner_b.alert_text(a).split("\n")
        self.assertEqual(lines[2], "📦 45 sh $5K (risk $495)  ·  90 sh $10K (risk $990)")
        i = lines.index("🎯 <b>EMA-trail exits</b>")
        self.assertTrue(lines[i + 1].startswith("🛑 Stop $94.05"))
        self.assertEqual(lines[i + 2], "📦 45 sh $5K (risk $718)  ·  90 sh $10K (risk $1,436)")

    def test_alert_without_ema_fields_has_no_block(self):
        a = {k: v for k, v in self.alert().items() if not k.startswith("ema_")}
        self.assertNotIn("EMA-trail", scanner_b.alert_text(a))

    def test_build_alert_carries_the_levels(self):
        ev = {"day": DAY.isoformat(), "signal_bar": ts(DAY, "10:00").isoformat(), "price": 110.0, "lod": 100.0,
              "stop": 99.0, "rth_high": 110.0, "open": 104.0, "prior_close": 100.0, "vwap": None,
              "values": {"D3": 4.0, "I3": 2.5, "I1": 105.0, "I2": 109.0, "D1": 108.0, "D2": 90.0}}
        a = scanner_b.build_alert("X", ev, ts(DAY, "10:05").to_pydatetime(), 1, [])
        self.assertAlmostEqual(a["ema_stop"], 99.0)
        self.assertAlmostEqual(a["ema_level_2R"], 132.0)


class TestEodLineAndKill(unittest.TestCase):
    def rows(self):
        mk = lambda s, rs, r, b, x: {"status": "ok", "symbol": s, "rule_set": rs, "r_net": r, "r_baseline_net": b,
                                     "r_random_mean": x, "over_daily_cap": False}
        return [mk("AAA", "swing-trail", 0.5, 1.0, 0.1), mk("BBB", "swing-trail", -1.0, -0.5, -0.3),
                mk("AAA", "EMA-trail", 0.25, 0.5, 0.0), mk("BBB", "EMA-trail", 0.10, -0.5, 0.2)]

    def test_line_shows_both_sets(self):
        s = score_eod.summary_line(DAY, self.rows())
        self.assertIn("2 scored, swing-trail -0.50R net (avg -0.25R) · EMA-trail +0.35R net (avg +0.17R)", s)
        self.assertIn("baseline +0.50R / EMA-trail +0.00R", s)
        self.assertIn("random entries avg -0.10R / EMA-trail +0.10R", s)
        self.assertIn("AAA +0.50R / +0.25R, BBB -1.00R / +0.10R (swing-trail / EMA-trail)", s)

    def test_line_always_shows_both_sets(self):
        old = [{k: v for k, v in r.items() if k != "rule_set"} for r in self.rows()[:2]]
        self.assertEqual(score_eod.summary_line(DAY, old),
                         f"EOD {DAY}: 2 scored, swing-trail -0.50R net (avg -0.25R) · EMA-trail none scored; "
                         "baseline +0.50R; random entries avg -0.10R. AAA +0.50R / n/a, BBB -1.00R / n/a "
                         "(swing-trail / EMA-trail)")

    def test_ema_trail_shown_when_swing_trail_has_nothing_scorable(self):
        rows = self.rows()
        rows[0] = {"status": "entry_at_or_below_stop", "symbol": "AAA", "rule_set": "swing-trail"}
        rows[1] = {"status": "entry_at_or_below_stop", "symbol": "BBB", "rule_set": "swing-trail"}
        s = score_eod.summary_line(DAY, rows)
        self.assertEqual(s, f"EOD {DAY}: 2 alerts, swing-trail none scorable (entry_at_or_below_stop, "
                            "entry_at_or_below_stop) · EMA-trail +0.35R net (avg +0.17R); baseline EMA-trail +0.00R; "
                            "random entries avg EMA-trail +0.10R. AAA n/a / +0.25R, BBB n/a / +0.10R (swing-trail / EMA-trail)")

    def test_cold_ema_flagged(self):
        rows = self.rows()
        rows[3]["ema_warmup_sessions"] = 0
        rows[2]["ema_warmup_sessions"] = 20
        self.assertTrue(score_eod.summary_line(DAY, rows).endswith(
            ". ⚠ EMA-trail 21-EMA not warmed (0 prior sessions): BBB"))

    def test_kill_rules_per_set(self):
        old = [{"status": "ok", "r_net": -1.0, "r_random_mean": 0.0, "date": "2026-10-21", "exit_time": f"{i:05d}"}
               for i in range(30)]                                   # rows with no rule_set: swing-trail
        pm_rows = [dict(r, r_net=0.5, rule_set="EMA-trail") for r in old]
        allr = old + pm_rows
        self.assertTrue(score_eod.kill_check(allr).startswith("KILL RULE TRIPPED"))
        self.assertTrue(score_eod.kill_check(allr, rule_set="EMA-trail").startswith("kill rules OK"))
        self.assertIsNone(score_eod.kill_check(pm_rows[:29], rule_set="EMA-trail"))


class TestKillDrawdownPerSet(unittest.TestCase):
    def test_config_maps_each_exit_set_to_its_own_limit(self):
        self.assertGreater(C.BACKTEST_WORST_DD_R, 0)
        self.assertGreater(C.EMA_TRAIL_WORST_DD_R, 0)
        self.assertEqual(C.BACKTEST_WORST_DD_BY_SET, {"swing-trail": C.BACKTEST_WORST_DD_R, "EMA-trail": C.EMA_TRAIL_WORST_DD_R})

    def rows(self, rs, rule_set=None):
        out = [{"status": "ok", "r_net": r, "r_random_mean": -5.0, "date": "2026-10-21", "exit_time": f"{i:05d}"}
               for i, r in enumerate(rs)]
        return [dict(r, rule_set=rule_set) for r in out] if rule_set else out

    def test_each_set_uses_its_own_worst_drawdown(self):
        rs = [1.0] * 18 + [-1.0] * 12                                  # drawdown 12.0R: between 11.0 and 12.5
        rj = score_eod.kill_check(self.rows(rs))
        pm = score_eod.kill_check(self.rows(rs, "EMA-trail"), rule_set="EMA-trail")
        self.assertTrue(rj.startswith("kill rules OK"), rj)
        self.assertIn("backtest worst 12.5R", rj)
        self.assertTrue(pm.startswith("KILL RULE TRIPPED: drawdown 12.0R > worst backtest 11.0R"), pm)
        self.assertIn("not set", score_eod.kill_check(self.rows(rs), worst_bt_dd=None))   # explicit None still allowed
        # an explicit number overrides each set's own value
        pm_over = score_eod.kill_check(self.rows(rs, "EMA-trail"), worst_bt_dd=20.0, rule_set="EMA-trail")
        self.assertTrue(pm_over.startswith("kill rules OK"), pm_over)
        self.assertIn("backtest worst 20.0R", pm_over)
        rj_over = score_eod.kill_check(self.rows(rs), worst_bt_dd=5.0)
        self.assertTrue(rj_over.startswith("KILL RULE TRIPPED: drawdown 12.0R > worst backtest 5.0R"), rj_over)


class TestCsvBackCompat(unittest.TestCase):
    def test_old_file_migrated_and_read_as_swing_trail(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "alerts.csv"
            old_fields = [f for f in score_eod.FIELDS if f not in ("rule_set", "pm_high", "lod", "ema_warmup_sessions")]
            with open(p, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=old_fields)
                w.writeheader()
                w.writerow({"date": "2026-10-26", "symbol": "OLD", "r_net": "0.05", "status": "ok"})
            score_eod.append_csv([{"date": "2026-10-27", "symbol": "NEW", "r_net": 0.3, "status": "ok",
                                   "rule_set": "EMA-trail"}], p)
            with open(p) as f:
                self.assertEqual(next(csv.reader(f)), score_eod.FIELDS)
            rows = score_eod.read_csv(p)
            self.assertEqual([(r["symbol"], r["r_net"], r["rule_set"]) for r in rows],
                             [("OLD", "0.05", "swing-trail"), ("NEW", "0.3", "EMA-trail")])

    def test_rule_set_of(self):
        self.assertEqual(score_eod.rule_set_of({}), "swing-trail")
        self.assertEqual(score_eod.rule_set_of({"rule_set": ""}), "swing-trail")
        self.assertEqual(score_eod.rule_set_of({"rule_set": "EMA-trail"}), "EMA-trail")


class TestThinHistory(unittest.TestCase):
    """Some class shares have daily bars on only about 15% of sessions."""

    def sessions(self, n, end=DAY):
        out, d = [], end - dt.timedelta(days=1)
        while len(out) < n:
            if d.weekday() < 5:
                out.append(pd.Timestamp(d))
            d -= dt.timedelta(days=1)
        return sorted(out)

    @staticmethod
    def fr(idx, vol=100.0):
        """A daily frame on these dates; default volume 100 shares/day (a rarely traded class share)."""
        return pd.DataFrame({"volume": float(vol)}, index=pd.DatetimeIndex(list(idx)))

    def test_thin_names_dropped_empty_not_judged(self):
        full = self.sessions(100)
        f = self.fr
        dates = {"AAA": f(full), "THN/B": f(full[::7]), "NONE": f([]), "NEW": f(full[-20:]),
                 "OK90": f(full[:46] + full[52:])}                     # 54/60 in the window = 90%
        t = universe.thin_history(dates, DAY)
        self.assertEqual(sorted(t), ["THN/B"])                       # NEW judged from its first bar
        self.assertEqual(t["THN/B"], (9, 60))                          # last 60 sessions only

    def test_old_holes_outside_the_last_60_sessions_are_kept(self):
        full = self.sessions(200)
        t = universe.thin_history({"AAA": self.fr(full), "BACK": self.fr(full[:140:4] + full[140:])}, DAY)
        self.assertEqual(t, {})                                         # thin for months, then 60 full sessions
        t = universe.thin_history({"AAA": self.fr(full), "BACK": self.fr(full[:140:4] + full[141:])}, DAY)
        self.assertEqual(t, {})                                         # 59/60 still >= 90%
        t = universe.thin_history({"AAA": self.fr(full), "BACK": self.fr(full[:150:4] + full[150:])}, DAY)
        self.assertEqual(sorted(t), ["BACK"])                           # holes inside the window still count

    def test_thin_but_liquid_is_kept(self):
        full = self.sessions(100)
        t = universe.thin_history({"AAA": self.fr(full, 1e6), "CUT": self.fr(full[:50], 74_000),
                                   "HOLES": self.fr(full[::3], 30_000), "GHOST": self.fr(full[::3], 19_999)}, DAY)
        self.assertEqual(sorted(t), ["GHOST"])                          # median < PM_MIN_VOLUME and < 90% covered
        self.assertEqual(C.PM_MIN_VOLUME, 20_000)                       # read, never changed

    def test_fixture_files_thin_class_shares_dropped_others_kept(self):
        fx = Path(__file__).resolve().parent / "fixtures"              # synthetic: fixtures/make_fixtures.py
        data = {s: pd.read_csv(fx / f"daily_{s.replace('/', '_')}.csv", index_col=0, parse_dates=True)
                for s in ("THN/B", "THQ/B", "LIQ/B", "MODR")}
        t = universe.thin_history(data, dt.date(2026, 10, 27))
        self.assertEqual(sorted(t), ["THN/B", "THQ/B"])                # MODR has gaps but trades ~74K a day: kept
        self.assertTrue(universe.sparse_daily(data["THN/B"], dt.date(2026, 10, 27)))
        self.assertTrue(universe.sparse_daily(data["THQ/B"], dt.date(2026, 10, 27)))
        self.assertFalse(universe.sparse_daily(data["MODR"], dt.date(2026, 10, 27)))
        self.assertFalse(universe.sparse_daily(data["LIQ/B"], dt.date(2026, 10, 27)))

    def test_each_name_judged_up_to_its_own_cache_date(self):
        full = self.sessions(100)
        old_cache = full[:60]                                          # fetched 40 sessions ago, complete then
        t = universe.thin_history({"AAA": self.fr(full), "OLD": self.fr(old_cache)},
                                  {"AAA": DAY, "OLD": full[60].date()})
        self.assertEqual(t, {})

    def reader(self, table):
        def fn(s):
            v = table[s]
            if isinstance(v, Exception):
                raise v
            idx, asof = v
            return (idx if isinstance(idx, pd.DataFrame) else self.fr(idx)), asof
        return fn

    def test_drop_step_keeps_unknowns_and_summarises(self):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(60)}
        table.update({"THN/B": (full[::5], DAY), "EMPTY": ([], DAY), "NOCACHE": FileNotFoundError("x"),
                      "ERR": ValueError("bad csv")})
        logged = []
        kept = universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), logged.append)
        self.assertEqual(sorted(set(table) - {r["schwab_symbol"] for r in kept}), ["THN/B"])
        self.assertEqual(universe.LAST_SUMMARY, "thin daily history: 1 dropped of 61 checked; 3 unchecked, kept "
                                                "(1 no cache, 1 empty, 1 unreadable); last build's drops refreshed 0/0")
        self.assertEqual(universe.LAST_DROPPED, ["THN/B"])
        self.assertIn("dropped THN/B 10/50", logged[0])
        self.assertIn("empty EMPTY", logged[0])
        self.assertIn("unreadable ERR (ValueError)", logged[0])

    def test_too_many_drops_drop_none_and_raise(self):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(40)}
        table.update({"T1": (full[::5], DAY), "T2": (full[::5], DAY)})       # 2/42 = 4.8% > 2%
        with self.assertRaises(universe.UniverseShrink) as e:
            universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), lambda *_: None)
        self.assertIn("2/42 names would drop for thin daily history", str(e.exception))

    def test_refused_build_logs_refused_and_zero_dropped(self):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(40)}
        table.update({"T1": (full[::5], DAY), "T2": (full[::5], DAY)})
        logged = []
        with self.assertRaises(universe.UniverseShrink):
            universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), logged.append)
        self.assertTrue(universe.LAST_SUMMARY.startswith("thin daily history: REFUSED, 0 dropped (2/42 would drop > 2%)"))
        self.assertIn("would drop: T1 10/50, T2 10/50", logged[0])
        self.assertNotIn("2 dropped", logged[0])

    def test_last_builds_drops_are_refreshed_and_can_come_back(self):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(200)}
        table.update({"BACK": (full[::5], DAY), "STILL": (full[::5], DAY), "FAILS": (full, DAY), "NEVER": (full, DAY)})
        calls = []

        def refresh(s):                                                # a fresh fetch rewrites the cache
            calls.append(s)
            if s == "FAILS":
                raise RuntimeError("HTTP 500")
            if s == "BACK":
                table["BACK"] = (full, DAY)
        logged = []
        kept = universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), logged.append,
                                          refresh_fn=refresh, prev_dropped=["BACK", "STILL", "FAILS", "GONE"])
        self.assertEqual(calls, ["BACK", "STILL", "FAILS"])            # GONE left the cap list: no call; NEVER not dropped
        out = {r["schwab_symbol"] for r in kept}
        self.assertIn("BACK", out)                                     # trades normally again: comes back
        self.assertNotIn("STILL", out)
        self.assertNotIn("FAILS", out)                                 # refresh failed: stays dropped, logged
        self.assertIn("NEVER", out)
        self.assertIn("FAILS (refresh RuntimeError)", logged[0])
        self.assertIn("last build's drops refreshed 2/3", universe.LAST_SUMMARY)

    def test_refresh_is_bounded(self):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(400)}
        prev = [f"S{i}" for i in range(5)]
        calls = []
        with mock.patch.object(C, "UNIVERSE_THIN_REFRESH_MAX", 3):
            kept = universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), lambda *_: None,
                                              refresh_fn=calls.append, prev_dropped=prev)
        self.assertEqual(calls, ["S0", "S1", "S2"])
        self.assertEqual(sorted(set(table) - {r["schwab_symbol"] for r in kept}), ["S3", "S4"])   # over the cap: stay dropped

    def test_cached_daily_dates_reads_the_cache_only(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "CACHE", Path(d)):
            (Path(d) / "daily").mkdir()
            pd.DataFrame({"close": [1.0, 2.0]}, index=self.sessions(2)).to_csv(Path(d) / "daily" / "THN_B.csv")
            with self.assertRaises(FileNotFoundError):                 # no .fetched stamp yet
                universe.cached_daily_dates("THN/B")
            (Path(d) / "daily" / "THN_B.fetched").write_text("2026-10-21")
            ds, asof = universe.cached_daily_dates("THN/B")
            self.assertEqual((len(ds), asof), (2, DAY))
            with self.assertRaises(FileNotFoundError):
                universe.cached_daily_dates("ZZZ")

    def test_sparse_daily_single_name(self):
        full = self.sessions(200)
        f = self.fr
        self.assertFalse(universe.sparse_daily(f(full), DAY))
        self.assertTrue(universe.sparse_daily(f(full[::6]), DAY))
        self.assertFalse(universe.sparse_daily(pd.DataFrame(), DAY))  # empty = unknown: FAILED stays
        self.assertFalse(universe.sparse_daily(None, DAY))
        self.assertFalse(universe.sparse_daily(f([pd.Timestamp(DAY)]), DAY))      # no bar before the day
        self.assertFalse(universe.sparse_daily(pd.DataFrame(index=full[::6]), DAY))   # no volume column: unknown
        self.assertFalse(universe.sparse_daily(f(full[-10:]), DAY))   # a recent listing
        self.assertFalse(universe.sparse_daily(f(full[::6], 1e6), DAY))           # thin but liquid: FAILED stays
        self.assertFalse(universe.sparse_daily(f(full[:-40], 5e5), DAY))          # liquid, history cut short
        self.assertFalse(universe.sparse_daily(f(full[:-100], 5e5), DAY))         # cut before the whole window
        self.assertFalse(universe.sparse_daily(f(full[:120:5] + full[-60:]), DAY))   # old holes only
        with mock.patch("market_calendar.trading_days_between", side_effect=__import__("market_calendar").CalendarMissing("x")):
            self.assertFalse(universe.sparse_daily(f(full[::6]), DAY))  # unknown year: FAILED stays

    def test_l1_wrong_shape_save_file_is_empty_and_logged(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)):
            f = Path(d) / universe.THIN_DROPPED_FILE
            self.assertEqual(universe.load_thin_dropped(), [])          # missing: [] silently
            for body in ('{"dropped": null}', '{"dropped": 5}', '{"dropped": [1, 2]}', '{"dropped": [["x"]]}',
                         '{"dropped": "THN/B"}', '[1, 2]', '5', '{}', '{"dropped"', ''):
                f.write_text(body)
                logged = []
                self.assertEqual(universe.load_thin_dropped(logged.append), [], body)
                self.assertEqual(len(logged), 1, body)
            f.write_text('{"built": "2026-10-27", "dropped": ["THN/B", "THQ/B"]}')
            self.assertEqual(universe.load_thin_dropped(), ["THN/B", "THQ/B"])

    def test_l1_save_is_atomic_and_makes_the_folder(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d) / "fresh"):
            universe.save_thin_dropped(["THN/B"], DAY)                  # no data/ folder yet
            self.assertEqual(universe.load_thin_dropped(), ["THN/B"])
            f = C.DATA / universe.THIN_DROPPED_FILE
            before = f.read_text()
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    universe.save_thin_dropped(["X"], DAY)
            self.assertEqual(f.read_text(), before)                     # interrupted write: old file whole

    def breaker_run(self, refresh, n=10, clock=None):
        full = self.sessions(50)
        table = {f"S{i}": (full, DAY) for i in range(1000)}            # 9 forced drops stay under the 2% cap
        prev = [f"S{i}" for i in range(n)]
        logged = []
        kept = universe.drop_thin_history([{"schwab_symbol": s} for s in table], self.reader(table), logged.append,
                                          refresh_fn=refresh, prev_dropped=prev, clock=clock)
        return {r["schwab_symbol"] for r in kept}, logged[0]

    def test_l2_breaker_stops_after_3_consecutive_failures(self):
        calls = []

        def refresh(s):
            calls.append(s)
            if s != "S0":
                raise RuntimeError("HTTP 503")
        kept, line = self.breaker_run(refresh)
        self.assertEqual(calls, ["S0", "S1", "S2", "S3"])              # S0 ok, then 3 fails in a row: stop
        self.assertIn("S0", kept)
        self.assertTrue(all(f"S{i}" not in kept for i in range(1, 10)))   # not refreshed = stay dropped
        self.assertIn("S4 (not refreshed: breaker after 3 failed or slow)", line)

    def test_l2_slow_answers_count_and_a_good_one_resets(self):
        t = [0.0]
        calls = []

        def refresh(s):
            calls.append(s)
            t[0] += 11.0 if s in ("S0", "S1", "S3", "S4", "S5") else 1.0   # S2 fast: resets the count
        kept, line = self.breaker_run(refresh, clock=lambda: t[0])
        self.assertEqual(calls, ["S0", "S1", "S2", "S3", "S4", "S5"])
        self.assertIn("S6 (not refreshed: breaker after 3 failed or slow)", line)

    def test_l2_time_budget(self):
        t = [0.0]
        calls = []

        def refresh(s):
            calls.append(s)
            t[0] += 9.0                                                 # under the slow limit, but adds up
        with mock.patch.object(C, "UNIVERSE_REFRESH_BUDGET_SECONDS", 30):
            kept, line = self.breaker_run(refresh, clock=lambda: t[0])
        self.assertEqual(calls, ["S0", "S1", "S2", "S3"])              # 36 s used > 30: stop before S4
        self.assertIn("S4 (not refreshed: time budget)", line)
        self.assertEqual(C.UNIVERSE_REFRESH_MAX_FAILS, 3)
        self.assertEqual(C.UNIVERSE_REFRESH_SLOW_SECONDS, 10)
        self.assertEqual(C.UNIVERSE_REFRESH_BUDGET_SECONDS, 120)

    def test_build_drops_thin_names_before_writing_without_schwab_history_calls(self):
        names = [f"A{i:02d}" for i in range(60)]
        nl = ("Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
              + "".join(f"{n}|{n} Inc - Common Stock|Q|N|N|100|N|N\n" for n in names) + "File Creation Time: x||||||||\n")
        ol = ("ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
              "THN.B|Thin Example Class B Common Stock|N|THN.B|N|100|N|THN.B\nFile Creation Time: x||||||||\n")
        resp = lambda t: mock.Mock(text=t, raise_for_status=lambda: None)
        full = self.sessions(60)
        import schwab_data as S
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "DATA", Path(d)), \
                mock.patch.object(C, "CACHE", Path(d) / "cache"), \
                mock.patch("requests.get", side_effect=[resp(nl), resp(ol)]), \
                mock.patch.object(S, "market_caps", lambda syms, stats: {s: (5e9, "EQUITY") for s in syms}), \
                mock.patch.object(S, "daily", side_effect=AssertionError("no history call")), \
                mock.patch("market_calendar.now_et", lambda: ts(DAY, "07:00").to_pydatetime()):
            cd = Path(d) / "cache" / "daily"
            cd.mkdir(parents=True)
            for n, idx in [(n, full) for n in names] + [("THN_B", full[::6])]:
                pd.DataFrame({"close": 1.0, "volume": 100.0}, index=idx).to_csv(cd / f"{n}.csv")
                (cd / f"{n}.fetched").write_text(DAY.isoformat())
            logged = []
            kept = universe.build(log=logged.append)
            self.assertEqual(len(kept), 60)
            with open(Path(d) / "universe.csv") as f:
                self.assertNotIn("THN/B", [r["schwab_symbol"] for r in csv.DictReader(f)])
            self.assertTrue(any("dropped THN/B 10/60" in x for x in logged))
            import json
            self.assertEqual(json.loads((Path(d) / universe.THIN_DROPPED_FILE).read_text())["dropped"], ["THN/B"])
            self.assertEqual(universe.load_thin_dropped(), ["THN/B"])


if __name__ == "__main__":
    unittest.main()
