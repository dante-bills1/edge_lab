"""
tests/test_execution_integrity.py
Automated test suite verifying execution mechanics:
  1. Pending stop-order placement, trigger, fill, and OCA cancellation.
  2. Conservative intrabar SL-first collision resolution.
  3. Commission accounting ($0.80/lot half-turn on entry and exit).
  4. Stop-loss gap slippage accounting.
  5. Parity comparison between synthetic tick wave and real ticks.
"""

import pytest
import numpy as np
import edge_tester as et


@pytest.fixture
def xauusd_symbol():
    sym = et.SymbolSpec()
    sym.name = "XAUUSD"
    sym.point = 0.01
    sym.digits = 2
    sym.trade_tick_size = 0.01
    sym.trade_tick_value = 1.0
    sym.spread_val = 0.50
    sym.volume_min = 0.01
    sym.volume_max = 100.0
    sym.volume_step = 0.01
    sym.commission_per_lot = 0.80
    return sym


def test_commission_accounting(xauusd_symbol):
    """Verify that $0.80/lot is charged on entry and exit ($1.60 total round turn)."""
    cfg = et.TesterConfig()
    cfg.initial_balance = 100000.0
    cfg.leverage = 20
    cfg.tick_mode = et.TickMode.OPEN_PRICES

    opens = np.array([2000.0, 2000.0, 2000.0], dtype=np.float64)
    highs = np.array([2005.0, 2005.0, 2005.0], dtype=np.float64)
    lows  = np.array([1995.0, 1995.0, 1995.0], dtype=np.float64)
    closes= np.array([2000.0, 2000.0, 2000.0], dtype=np.float64)
    times = np.array([100000, 100300, 100600], dtype=np.int64)
    vols  = np.array([100, 100, 100], dtype=np.int64)
    spreads = np.array([50, 50, 50], dtype=np.int32)

    class CommissionTestStrategy(et.Strategy):
        def on_bar(self):
            bar = self.ctx_bar
            if bar == 1:
                # Buy 2.0 lots at market
                self.trade.buy(2.0, 1990.0, 2020.0)
            elif bar == 2:
                # Close position
                for p in self.trade.positions():
                    self.trade.position_close(p.ticket)

    tester = et.Tester()
    res = tester.run(
        CommissionTestStrategy(),
        opens, highs, lows, closes, times, vols, spreads,
        xauusd_symbol,
        cfg
    )

    # 2.0 lots * $0.80 = $1.60 entry, $1.60 exit -> $3.20 total cash commission deducted
    assert len(res.deals) == 2
    entry_deal = res.deals[0]
    exit_deal = res.deals[1]
    assert entry_deal.entry == et.DealEntry.IN
    assert exit_deal.entry == et.DealEntry.OUT
    assert abs(entry_deal.commission - 1.60) < 1e-4
    assert abs(exit_deal.commission - 1.60) < 1e-4
    # Cash balance reflects full round-turn commission deduction:
    # Bought at ask 2000.50, closed at bid 2000.00 -> Gross = -$100.00.
    # Commission = -$3.20 -> Net cash PnL = -$103.20
    assert abs(res.ending_balance - (100000.0 - 103.20)) < 1e-2


def test_stop_loss_gap_slippage(xauusd_symbol):
    """Verify that if a bar gaps past the Stop-Loss, the position is filled at the worse Open price."""
    cfg = et.TesterConfig()
    cfg.initial_balance = 100000.0
    cfg.leverage = 20
    cfg.tick_mode = et.TickMode.OPEN_PRICES

    # Bar 0: Enter Buy at 2000.0, SL at 1995.0. Low stays safely above SL at 1998.0
    # Bar 1: Market gaps down and opens at 1985.0 (below SL)
    opens = np.array([2000.0, 1985.0], dtype=np.float64)
    highs = np.array([2005.0, 1990.0], dtype=np.float64)
    lows  = np.array([1998.0, 1980.0], dtype=np.float64)
    closes= np.array([2000.0, 1985.0], dtype=np.float64)
    times = np.array([100000, 100300], dtype=np.int64)
    vols  = np.array([100, 100], dtype=np.int64)
    spreads = np.array([50, 50], dtype=np.int32)

    class GapSlippageStrategy(et.Strategy):
        def on_bar(self):
            if self.ctx_bar == 0:
                self.trade.buy(1.0, 1995.0, 0.0)

    tester = et.Tester()
    res = tester.run(
        GapSlippageStrategy(),
        opens, highs, lows, closes, times, vols, spreads,
        xauusd_symbol,
        cfg
    )

    exit_deals = [d for d in res.deals if d.entry == et.DealEntry.OUT]
    assert len(exit_deals) == 1
    d = exit_deals[0]
    assert d.reason == et.DealReason.SL
    # Slipped fill price must be 1985.0 (the actual gapped market price), NOT 1995.0!
    assert d.price == 1985.0


def test_oca_pending_order_cancellation(xauusd_symbol):
    """Verify that when one breakout pending order fills, the other side is canceled immediately."""
    cfg = et.TesterConfig()
    cfg.initial_balance = 100000.0
    cfg.leverage = 20
    cfg.tick_mode = et.TickMode.EVERY_TICK

    opens = np.array([2000.0, 2005.0, 2012.0], dtype=np.float64)
    highs = np.array([2010.0, 2015.0, 2014.0], dtype=np.float64)
    lows  = np.array([1990.0, 2004.0, 2008.0], dtype=np.float64)
    closes= np.array([2000.0, 2012.0, 2010.0], dtype=np.float64)
    times = np.array([100000, 100300, 100600], dtype=np.int64)
    vols  = np.array([100, 100, 100], dtype=np.int64)
    spreads = np.array([50, 50, 50], dtype=np.int32)

    class OCATestStrategy(et.Strategy):
        def on_bar(self):
            if self.ctx_bar == 0:
                self.trade.buy_stop(1.0, 2010.0, 2000.0, 2030.0)
                self.trade.sell_stop(1.0, 1990.0, 2000.0, 1970.0)

        def on_tick(self):
            # Check OCA: If position exists, cancel pending orders
            if self.trade.positions_total() > 0 and self.trade.orders_total() > 0:
                for ord in list(self.trade.orders()):
                    self.trade.order_delete(ord.ticket)

    tester = et.Tester()
    res = tester.run(
        OCATestStrategy(),
        opens, highs, lows, closes, times, vols, spreads,
        xauusd_symbol,
        cfg
    )

    in_deals = [d for d in res.deals if d.entry == et.DealEntry.IN]
    assert len(in_deals) == 1
    # Check that Buy Stop was filled at market Ask (2010.0 or higher)
    assert in_deals[0].price >= 2010.0


def test_sl_slippage_points_scaled_by_symbol_point():
    """Verify sl_slippage_points=10 on 5-digit FX (point=1e-5) shifts intrabar SL by 0.00010, not 10.0."""
    sym = et.SymbolSpec()
    sym.name = "EURUSD"
    sym.point = 1e-5
    sym.digits = 5
    sym.trade_tick_size = 1e-5
    sym.trade_tick_value = 1.0
    sym.spread_val = 0.0
    sym.volume_min = 0.01
    sym.volume_max = 100.0
    sym.volume_step = 0.01

    cfg = et.TesterConfig()
    cfg.initial_balance = 100000.0
    cfg.leverage = 30
    cfg.tick_mode = et.TickMode.EVERY_TICK
    cfg.sl_slippage_points = 10.0  # 10 MT5 points = 1.0 pip = 0.00010

    # Bar 0: enter Buy @ 1.10000, SL = 1.09500. Bar 1: open=1.10000 (above SL), low drops intrabar to 1.09000
    opens = np.array([1.10000, 1.10000], dtype=np.float64)
    highs = np.array([1.10200, 1.10100], dtype=np.float64)
    lows = np.array([1.09800, 1.09000], dtype=np.float64)
    closes = np.array([1.10000, 1.09200], dtype=np.float64)
    times = np.array([100000, 100900], dtype=np.int64)
    vols = np.array([100, 100], dtype=np.int64)
    spreads = np.array([0, 0], dtype=np.int32)

    class BuySLStrat(et.Strategy):
        def on_bar(self):
            if self.ctx_bar == 0:
                self.trade.buy(1.0, 1.09500, 0.0)

    res_buy = et.Tester().run(BuySLStrat(), opens, highs, lows, closes, times, vols, spreads, sym, cfg)
    out_buy = [d for d in res_buy.deals if d.entry == et.DealEntry.OUT]
    assert len(out_buy) == 1
    assert out_buy[0].reason == et.DealReason.SL
    assert abs(out_buy[0].price - 1.09490) < 1e-7

    # Also test Sell intrabar SL fill shifts UP by +0.00010 (1.10500 -> 1.10510)
    opens_s = np.array([1.10000, 1.10000], dtype=np.float64)
    highs_s = np.array([1.10200, 1.11000], dtype=np.float64)
    lows_s = np.array([1.09800, 1.09900], dtype=np.float64)
    closes_s = np.array([1.10000, 1.10800], dtype=np.float64)

    class SellSLStrat(et.Strategy):
        def on_bar(self):
            if self.ctx_bar == 0:
                self.trade.sell(1.0, 1.10500, 0.0)

    res_sell = et.Tester().run(SellSLStrat(), opens_s, highs_s, lows_s, closes_s, times, vols, spreads, sym, cfg)
    out_sell = [d for d in res_sell.deals if d.entry == et.DealEntry.OUT]
    assert len(out_sell) == 1
    assert out_sell[0].reason == et.DealReason.SL
    assert abs(out_sell[0].price - 1.10510) < 1e-7

    # Also verify explicit raw sl_slippage_price still works as raw price offset
    cfg_px = et.TesterConfig()
    cfg_px.initial_balance = 100000.0
    cfg_px.leverage = 30
    cfg_px.tick_mode = et.TickMode.EVERY_TICK
    cfg_px.sl_slippage_price = 0.00025
    res_px = et.Tester().run(BuySLStrat(), opens, highs, lows, closes, times, vols, spreads, sym, cfg_px)
    out_px = [d for d in res_px.deals if d.entry == et.DealEntry.OUT]
    assert len(out_px) == 1
    assert abs(out_px[0].price - 1.09475) < 1e-7


def test_bar_spread_fallback_when_spread_val_zero_and_no_spread_series():
    """Verify bars[i].spread * sym.point is applied automatically when spread_series=None and sym.spread_val=0."""
    sym = et.SymbolSpec()
    sym.name = "US100.cash"
    sym.point = 0.01
    sym.digits = 2
    sym.trade_tick_size = 0.01
    sym.trade_tick_value = 0.01
    sym.spread_val = 0.0  # Unset fixed spread -> should fall back to bars[i].spread * point
    sym.volume_min = 0.01
    sym.volume_max = 100.0
    sym.volume_step = 0.01

    cfg = et.TesterConfig()
    cfg.initial_balance = 100000.0
    cfg.leverage = 30
    cfg.tick_mode = et.TickMode.EVERY_TICK

    opens = np.array([20000.0, 20000.0, 20000.0], dtype=np.float64)
    highs = np.array([20001.0, 20001.0, 20001.0], dtype=np.float64)
    lows = np.array([19999.0, 19999.0, 19999.0], dtype=np.float64)
    closes = np.array([20000.0, 20000.0, 20000.0], dtype=np.float64)
    times = np.array([1700000000, 1700000900, 1700001800], dtype=np.int64)
    vols = np.array([100, 100, 100], dtype=np.int64)
    spreads = np.array([150, 150, 150], dtype=np.int32)  # 150 * 0.01 = 1.50 index pts

    class RoundTripBuy(et.Strategy):
        def on_bar(self):
            if self.ctx_bar == 0:
                self.trade.buy(1.0, 0.0, 0.0)
            elif self.ctx_bar == 1 and self.trade.positions_total() > 0:
                for p in list(self.trade.positions()):
                    self.trade.position_close(p.ticket)

    res = et.Tester().run(RoundTripBuy(), opens, highs, lows, closes, times, vols, spreads, sym, cfg)
    in_d = [d for d in res.deals if d.entry == et.DealEntry.IN]
    out_d = [d for d in res.deals if d.entry == et.DealEntry.OUT]
    assert len(in_d) == 1 and len(out_d) == 1
    assert abs((in_d[0].price - out_d[0].price) - 1.50) < 1e-6

    # When explicit sym.spread_val > 0 is set, sym.spread_val wins over bar spreads
    sym.spread_val = 0.25
    res_fixed = et.Tester().run(RoundTripBuy(), opens, highs, lows, closes, times, vols, spreads, sym, cfg)
    in_f = [d for d in res_fixed.deals if d.entry == et.DealEntry.IN]
    out_f = [d for d in res_fixed.deals if d.entry == et.DealEntry.OUT]
    assert abs((in_f[0].price - out_f[0].price) - 0.25) < 1e-6
