#!/usr/bin/env python3
"""POWER mode: everything the contract can give, counted once.

Pinned to 8/12/2026, when POWER offered 15 A with 1733 W of house load while the
contract allowed 23. The branch added `max(0, surplus)` -- already PV minus the
house -- to an "available grid" term that subtracted the house again, so the car
was charged for the house twice and the mode came out weakest exactly when the
house was busiest.

The battery had the mirror-image fault, added both on its own and inside that
term, claiming 5 kW of battery where 2.5 kW exists. The import clamp caught it,
which is why it never showed up as a tripped meter -- only as a mode whose own
numbers meant nothing.
"""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "custom_components", "evcontrol"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):  # pragma: no cover
    pass

from helpers import (  # noqa: E402
    calculate_available_current,
    grid_import_cap_amps,
)

VOLTAGE = 224.7
GRID_LIMIT_W = 6000.0
MARGIN_W = 1000.0
CHARGER_MIN = 6.0
CHARGER_MAX = 32.0
BATTERY_MIN_SOC = 30.0


def power(house_w, pv_w, battery_soc=20.0, battery_w=0.0, margin=MARGIN_W,
          charger_max=CHARGER_MAX):
    """POWER mode as the coordinator calls it: surplus is already pv - house."""
    return calculate_available_current(
        pv_w - house_w,            # surplus
        battery_w,
        GRID_LIMIT_W / 1000.0,
        battery_soc,
        70.0,                      # battery_start_charge_soc
        VOLTAGE,
        CHARGER_MIN,
        charger_max,
        "power",
        battery_min_soc=BATTERY_MIN_SOC,
        house_consumption=house_w,
        safety_margin_watts=margin,
    )


def cap(house_w, pv_w, battery_soc=20.0, battery_w=0.0, margin=MARGIN_W):
    """The import ceiling the clamp enforces on every mode."""
    amps, _ = grid_import_cap_amps(
        grid_limit_w=GRID_LIMIT_W, margin_w=margin, house_w=house_w, pv_w=pv_w,
        voltage=VOLTAGE, charger_min_a=CHARGER_MIN, battery_signed_w=0.0,
        battery_available_w=battery_w if battery_soc > BATTERY_MIN_SOC else 0.0,
    )
    return amps


def imported_w(amps, house_w, pv_w, battery_soc=20.0, battery_w=0.0):
    """What the meter sees with the car drawing `amps`."""
    battery = battery_w if battery_soc > BATTERY_MIN_SOC else 0.0
    return house_w + amps * VOLTAGE - pv_w - battery


def test_the_house_is_charged_once():
    """The bug: 15 A offered where 23 were available, and why."""
    print("\n=== La casa si paga una volta sola ===")

    amps, reason = power(house_w=1733.0, pv_w=1990.0)
    ceiling = cap(house_w=1733.0, pv_w=1990.0)
    print("  casa 1733 W, PV 1990 W -> %.0f A (il tetto dice %.0f A)" % (amps, ceiling))
    print("  %s" % reason[:96])

    # The old answer was 15 A: surplus 257 W plus (6000 - 1733 - 1000).
    assert amps > 20.0, "e' tornata la doppia sottrazione: %.0f A" % amps
    assert abs(amps - ceiling) < 0.01, (amps, ceiling)

    # And it is the contract, not optimism: imports land on the budget.
    imp = imported_w(amps, 1733.0, 1990.0)
    print("  import con l'auto a %.0f A: %.0f W (budget %.0f W)"
          % (amps, imp, GRID_LIMIT_W - MARGIN_W))
    assert imp <= GRID_LIMIT_W - MARGIN_W + VOLTAGE, imp
    print("[OK] la casa viene sottratta una volta, e il budget regge")


def test_power_is_strongest_when_the_house_is_quiet():
    """More house load means less for the car -- monotonically, and only once."""
    print("\n=== Meno casa, piu' auto, in proporzione giusta ===")

    previous = None
    for house in (250.0, 1000.0, 1733.0, 2500.0, 3500.0):
        amps, _ = power(house_w=house, pv_w=1990.0)
        print("  casa %4.0f W -> %2.0f A" % (house, amps))
        if previous is not None:
            assert amps <= previous + 0.01, "non monotono: %s" % [previous, amps]
        previous = amps

    # A kilowatt of house load should cost the car about a kilowatt, not two.
    low, _ = power(house_w=500.0, pv_w=0.0)
    high, _ = power(house_w=1500.0, pv_w=0.0)
    cost_w = (low - high) * VOLTAGE
    print("  1000 W di casa in piu' costano all'auto %.0f W" % cost_w)
    assert 800.0 < cost_w < 1200.0, cost_w
    print("[OK] un watt di casa vale un watt, non due")


def test_the_battery_is_counted_once():
    """Above its floor the battery adds its drain -- once, not twice."""
    print("\n=== La batteria conta una volta ===")

    # A charger ceiling high enough that the battery's contribution is visible
    # rather than hidden behind the 32 A limit.
    without, _ = power(house_w=2000.0, pv_w=0.0, battery_soc=20.0,
                       battery_w=2500.0, charger_max=60.0)
    with_batt, _ = power(house_w=2000.0, pv_w=0.0, battery_soc=70.0,
                         battery_w=2500.0, charger_max=60.0)
    gained_w = (with_batt - without) * VOLTAGE
    print("  SOC 20%% (sotto il minimo): %.0f A" % without)
    print("  SOC 70%%: %.0f A  -> la batteria vale %.0f W" % (with_batt, gained_w))
    assert 2300.0 < gained_w < 2700.0, (
        "doppio conteggio o nessun conteggio: %.0f W" % gained_w
    )
    print("[OK] 2500 W configurati valgono 2500 W, non 5000")


def test_power_never_argues_with_the_clamp():
    """Swept wide: POWER asks for what the clamp would allow, never more.

    When the two disagreed, the clamp won a cycle later and the mode's own
    figure was fiction. Agreement is the property worth pinning.
    """
    print("\n=== POWER e il tetto dicono la stessa cosa ===")

    checked = 0
    for house in range(0, 6001, 250):
        for pv in (0.0, 1000.0, 2000.0, 4000.0):
            for soc, batt in ((20.0, 0.0), (70.0, 2500.0)):
                amps, reason = power(float(house), pv, soc, batt)
                ceiling = min(cap(float(house), pv, soc, batt), CHARGER_MAX)
                checked += 1
                assert amps <= ceiling + 0.01, (
                    "POWER %.0fA oltre il tetto %.0fA (casa %d, PV %.0f, SOC %.0f): %s"
                    % (amps, ceiling, house, pv, soc, reason)
                )
                if amps > 0.0:
                    imp = imported_w(amps, float(house), pv, soc, batt)
                    assert imp <= GRID_LIMIT_W - MARGIN_W + VOLTAGE, (
                        "sforo: %.0f W (casa %d, PV %.0f)" % (imp, house, pv)
                    )
    print("  %d combinazioni: nessun disaccordo, nessuno sforo" % checked)
    print("[OK] una sola risposta al soffitto, da due posti")


def test_below_the_charger_minimum_it_stops():
    """A setpoint the car ignores is not a smaller charge, it is no charge."""
    print("\n=== Sotto il minimo del caricatore si ferma ===")

    # House load eats almost the whole budget.
    amps, reason = power(house_w=4000.0, pv_w=0.0)
    print("  casa 4000 W -> %.0f A" % amps)
    print("  %s" % reason[:88])
    assert amps == 0.0, "offre %.0f A, che il caricatore non sa fare" % amps

    # And past the budget entirely.
    amps, _ = power(house_w=5500.0, pv_w=0.0)
    print("  casa 5500 W -> %.0f A" % amps)
    assert amps == 0.0
    print("[OK] zero, non una corrente finta")


def test_the_reserve_is_what_limits_the_top_end():
    """The ceiling is the contract less the reserve, and nothing else."""
    print("\n=== Il tetto in alto e' la riserva ===")

    for margin in (0.0, 500.0, 1000.0, 1500.0):
        amps, _ = power(house_w=200.0, pv_w=0.0, margin=margin, charger_max=60.0)
        expected = (GRID_LIMIT_W - margin - 200.0) / VOLTAGE
        print("  riserva %4.0f W -> %2.0f A (atteso %.1f)" % (margin, amps, expected))
        assert abs(amps - int(expected)) <= 1.0, (amps, expected)
    print("[OK] abbassare la riserva e' la leva per salire, e si vede")


if __name__ == "__main__":
    print("=" * 62)
    print("POWER MODE")
    print("=" * 62)
    test_the_house_is_charged_once()
    test_power_is_strongest_when_the_house_is_quiet()
    test_the_battery_is_counted_once()
    test_power_never_argues_with_the_clamp()
    test_below_the_charger_minimum_it_stops()
    test_the_reserve_is_what_limits_the_top_end()
    print()
    print("=" * 62)
    print("[OK] TUTTI I TEST PASSATI")
    print("=" * 62)
