import os
import time
from typing import Any

from .market_microstructure import SPREAD_BLOCK_PCT

PROFIT_TRIGGER_PCT = 2.0
# Odotus huipun jälkeen ennen myyntivalmiutta (tasaantuminen)
STABILIZE_WAIT_MS = 180 * 1000
STABILIZE_WAIT_MIN_MS = 45 * 1000
FAST_DUMP_PULLBACK_PCT = 0.5
FAST_DUMP_WINDOW_MS = 15 * 60 * 1000
RSI_OVERBOUGHT = 72.0
RSI_ELEVATED = 65.0
# Myy vasta kun hinta laskee tämän verran huipusta (pieni lasku, ei jokainen tick)
PULLBACK_FROM_PEAK_PCT = 0.35

# A + E: ATR-pohjainen trailing take-profit
PROFIT_TRIGGER_ATR_MULT = 1.2   # arming-kynnys = 1.2 x ATR%
PROFIT_TRIGGER_FLOOR_PCT = float(os.environ.get("PROFIT_TRIGGER_FLOOR_PCT", "1.6"))
PROFIT_TRIGGER_CAP_PCT = 5.0    # ja enintään tämä (lukitaan voitot aiemmin)
PULLBACK_ATR_MULT = 0.6         # trailing-stop = 0.6 x ATR% huipusta
PULLBACK_FLOOR_PCT = float(os.environ.get("PULLBACK_FLOOR_PCT", "0.45"))
PULLBACK_CAP_PCT = 3.0          # enimmäisanto huipusta ennen myyntiä
ROUND_TRIP_COST_PCT = 0.0       # Bitfinex: ei kaupankäyntikuluja (vain 30 % voittovero)

# 2: Porrastettu voiton kotiutus — lukitse osa voitosta ensimmäisessä portaassa,
# anna lopun ratsastaa trailing-stopilla (paras molemmista: turvattu voitto + nousuvara).
# Profit Pack v1: myöhempi/pienempi porras → avg win kasvaa vs stopit.
PARTIAL_TAKE_TRIGGER_PCT = float(os.environ.get("PARTIAL_TAKE_TRIGGER_PCT", "3.5"))
PARTIAL_TAKE_FRACTION = float(os.environ.get("PARTIAL_TAKE_FRACTION", "0.20"))
# Trailing aseistettu mutta hinta ei koskaan tipu kynnystä (bondit / flat):
# realisoi voitto sen sijaan että odotetaan päiviä 0.5 % pullbackia.
FORCE_EXIT_ARMED_STALE_HOURS = float(os.environ.get("FORCE_EXIT_ARMED_STALE_HOURS", "8"))
# Regime Core — majors: anna voittajien juosta (HODL-edge 94 pv).
MAJOR_PROFIT_TRIGGER_FLOOR_PCT = float(
    os.environ.get("MAJOR_PROFIT_TRIGGER_FLOOR_PCT", "4.5")
)
MAJOR_PULLBACK_FLOOR_PCT = float(os.environ.get("MAJOR_PULLBACK_FLOOR_PCT", "1.75"))
MAJOR_PARTIAL_TAKE_TRIGGER_PCT = float(
    os.environ.get("MAJOR_PARTIAL_TAKE_TRIGGER_PCT", "8.0")
)
MAJOR_FORCE_EXIT_ARMED_STALE_HOURS = float(
    os.environ.get("MAJOR_FORCE_EXIT_ARMED_STALE_HOURS", "0")
)  # 0 = pois majoreilta

# Pitkä pito + hiipuva 1h/flow → aiempi arm + tiukempi trailing
LONG_HOLD_EARLY_HOURS = 2.0
LONG_HOLD_STRICT_HOURS = 4.0
LONG_HOLD_EARLY_TRIGGER_MULT = float(os.environ.get("LONG_HOLD_EARLY_TRIGGER_MULT", "0.85"))
LONG_HOLD_STRICT_TRIGGER_MULT = float(os.environ.get("LONG_HOLD_STRICT_TRIGGER_MULT", "0.75"))
LONG_HOLD_1H_FADE_PCT = 0.0           # 1h-muutos ≤ tämä = hiipuminen
LONG_HOLD_MIN_PROFIT_PCT = 0.8        # alle tämän ei pakoteta aikaisempaa armia
# Partial take × pitkä pito: aiempi/isompi porras 1, ≥4 h + fade → ohita porras (koko trailing)
LONG_HOLD_PARTIAL_FRACTION_MULT = 1.5   # 20 % → 30 % kun ≥2 h + fade
LONG_HOLD_PARTIAL_FRACTION_CAP = 0.45


def default_profit_take_config() -> dict[str, Any]:
    return {
        "trigger_scale": 1.0,
        "pullback_scale": 1.0,
        "partial_trigger_scale": 1.0,
        "partial_fraction_scale": 1.0,
        "partial_enabled": True,
    }


def _scaled_config(config: dict[str, Any] | None) -> dict[str, Any]:
    merged = default_profit_take_config()
    if config:
        merged.update(config)
    return merged


def default_watch_state() -> dict[str, Any]:
    return {
        "active": False,
        "peakPrice": 0.0,
        "peakTime": 0,
        "prevPrice": 0.0,
        "armed": False,
        "tier1Taken": False,
    }


def _trigger_pct(
    atr_pct: float | None,
    config: dict[str, Any],
    *,
    is_major: bool = False,
) -> float:
    scale = float(config.get("trigger_scale", 1.0))
    floor = MAJOR_PROFIT_TRIGGER_FLOOR_PCT if is_major else PROFIT_TRIGGER_FLOOR_PCT
    cap = max(PROFIT_TRIGGER_CAP_PCT, floor) if is_major else PROFIT_TRIGGER_CAP_PCT
    if atr_pct and atr_pct > 0:
        return min(
            cap * scale,
            max(
                floor * scale,
                PROFIT_TRIGGER_ATR_MULT * scale * atr_pct,
            ),
        )
    base = PROFIT_TRIGGER_PCT if not is_major else max(PROFIT_TRIGGER_PCT, floor)
    return base * scale


def _pullback_threshold_pct(
    atr_pct: float | None,
    config: dict[str, Any],
    *,
    is_major: bool = False,
) -> float:
    scale = float(config.get("pullback_scale", 1.0))
    floor = MAJOR_PULLBACK_FLOOR_PCT if is_major else PULLBACK_FLOOR_PCT
    cap = max(PULLBACK_CAP_PCT, floor) if is_major else PULLBACK_CAP_PCT
    if atr_pct and atr_pct > 0:
        return min(
            cap * scale,
            max(floor * scale, PULLBACK_ATR_MULT * scale * atr_pct),
        )
    base = PULLBACK_FROM_PEAK_PCT if not is_major else floor
    return base * scale


def _momentum_fading(analysis: dict[str, Any] | None) -> bool:
    """1h heikko tai myyntialotteinen flow → momentum hiipuu."""
    if not analysis:
        return False
    ch1 = analysis.get("change1hPct")
    if ch1 is not None and float(ch1) <= LONG_HOLD_1H_FADE_PCT:
        return True
    flow = str(analysis.get("flowBucket") or "")
    return flow == "fl-"


def long_hold_trigger_mult(
    analysis: dict[str, Any] | None,
    hold_age_hours: float | None,
    profit_pct: float,
) -> tuple[float, list[str]]:
    """Aiempi voitto-oton arm pitkälle pidolle kun 1h/flow heikkenee."""
    if hold_age_hours is None or hold_age_hours < LONG_HOLD_EARLY_HOURS:
        return 1.0, []
    if profit_pct < LONG_HOLD_MIN_PROFIT_PCT:
        return 1.0, []
    if not _momentum_fading(analysis):
        return 1.0, []
    signals: list[str] = []
    ch1 = analysis.get("change1hPct") if analysis else None
    flow = (analysis or {}).get("flowBucket") or ""
    if ch1 is not None and float(ch1) <= LONG_HOLD_1H_FADE_PCT:
        signals.append(f"pito {hold_age_hours:.1f} h + 1h {float(ch1):+.1f} %")
    if flow == "fl-":
        signals.append(f"pito {hold_age_hours:.1f} h + myyntiflow")
    if hold_age_hours >= LONG_HOLD_STRICT_HOURS:
        return LONG_HOLD_STRICT_TRIGGER_MULT, signals or [
            f"pito {hold_age_hours:.1f} h + hiipuva momentum"
        ]
    return LONG_HOLD_EARLY_TRIGGER_MULT, signals or [
        f"pito {hold_age_hours:.1f} h + hiipuva momentum"
    ]


def long_hold_partial_policy(
    analysis: dict[str, Any] | None,
    hold_age_hours: float | None,
    profit_pct: float,
) -> dict[str, Any]:
    """
    Pitkä pito + fade → partial take -käyttäytyminen.

    ≥2 h: aiempi partial-kynnys (sama early_mult) + isompi osuus, loppu heti armed.
    ≥4 h: ohita partial — anna tiukan trailingin myydä koko position.
    """
    base = {
        "skip_partial": False,
        "trigger_mult": 1.0,
        "fraction_mult": 1.0,
        "arm_remainder": False,
        "signals": [],
    }
    mult, signals = long_hold_trigger_mult(analysis, hold_age_hours, profit_pct)
    if mult >= 1.0:
        return base
    if hold_age_hours is not None and hold_age_hours >= LONG_HOLD_STRICT_HOURS:
        return {
            "skip_partial": True,
            "trigger_mult": mult,
            "fraction_mult": 1.0,
            "arm_remainder": True,
            "signals": signals + ["pitkä pito: ohita porras 1 → trailing"],
        }
    return {
        "skip_partial": False,
        "trigger_mult": mult,
        "fraction_mult": LONG_HOLD_PARTIAL_FRACTION_MULT,
        "arm_remainder": True,
        "signals": signals + ["pito: isompi porras 1 + nopea trailing"],
    }


def compute_peak_exit_adjustments(
    analysis: dict[str, Any] | None,
    *,
    profit_pct: float,
    elapsed_ms: int,
    pullback_pct: float,
    learned: dict[str, Any] | None = None,
    hold_age_hours: float | None = None,
    skip_long_hold_fade: bool = False,
) -> dict[str, Any]:
    """
    Dynaaminen huippumyynti: RSI/MTF/book + opittu exit-setup + pitkä pito/1h/flow
    säätää tasaantumisodotusta ja trailing-rajaa.
    """
    signals: list[str] = []
    stabilize_mult = 1.0
    pullback_mult = 1.0
    force_arm = False
    force_sell = False

    if learned:
        stabilize_mult *= float(learned.get("stabilize_mult") or 1.0)
        pullback_mult *= float(learned.get("pullback_mult") or 1.0)
        if learned.get("learned"):
            signals.append("exit-oppiminen")

    rsi = float(analysis.get("rsi")) if analysis and analysis.get("rsi") is not None else None
    mtf = int(analysis.get("mtfAlign")) if analysis and analysis.get("mtfAlign") is not None else None
    book = (analysis or {}).get("bookBucket") or ""
    crowd = (analysis or {}).get("crowdBucket") or ""
    flow = (analysis or {}).get("flowBucket") or ""
    spread = float(analysis["bookSpreadPct"]) if analysis and analysis.get("bookSpreadPct") is not None else None

    if analysis and analysis.get("condBlocked") and profit_pct > 0:
        force_arm = True
        stabilize_mult *= 0.5
        pullback_mult *= 0.85
        signals.append("shadow-oppiminen: huono setup voitolla")

    if rsi is not None and rsi >= RSI_OVERBOUGHT and profit_pct >= PROFIT_TRIGGER_PCT:
        stabilize_mult *= 0.33
        pullback_mult *= 0.75
        signals.append(f"RSI {rsi:.0f} yliostettu")
    elif rsi is not None and rsi >= RSI_ELEVATED and profit_pct >= PROFIT_TRIGGER_PCT:
        stabilize_mult = min(stabilize_mult, stabilize_mult * 0.5)
        pullback_mult *= 0.85
        signals.append(f"RSI {rsi:.0f} korkea")

    if mtf is not None and mtf < 0:
        force_arm = True
        pullback_mult *= 0.88
        signals.append("MTF kääntynyt alas")

    if book == "bk-":
        pullback_mult *= 0.8
        signals.append("myyntipaine order bookissa")
    elif book == "bk+":
        pullback_mult = min(pullback_mult * 1.08, 1.25)

    if flow == "fl-":
        pullback_mult *= 0.88
        stabilize_mult *= 0.85
        signals.append("myyntialotteinen flow")
    elif flow == "fl+":
        pullback_mult = min(pullback_mult * 1.05, 1.25)

    if crowd == "crL" and profit_pct >= PARTIAL_TAKE_TRIGGER_PCT:
        stabilize_mult *= 0.7
        pullback_mult *= 0.85
        signals.append("crowd extreme long")

    if (
        spread is not None
        and spread >= SPREAD_BLOCK_PCT
        and profit_pct >= PROFIT_TRIGGER_PCT
    ):
        force_arm = True
        pullback_mult *= 0.75
        if pullback_pct > 0:
            force_sell = True
            signals.append(f"leveä spread {spread:.2f} % + lasku huipusta")

    if (
        elapsed_ms <= FAST_DUMP_WINDOW_MS
        and pullback_pct >= FAST_DUMP_PULLBACK_PCT
        and profit_pct >= PROFIT_TRIGGER_PCT
    ):
        force_arm = True
        force_sell = True
        signals.append(f"nopea lasku -{pullback_pct:.2f} % huipusta")

    # Pitkä pito + hiipuva momentum → tiukempi trailing (ei majoreille bull/neutral)
    if (
        not skip_long_hold_fade
        and hold_age_hours is not None
        and hold_age_hours >= LONG_HOLD_EARLY_HOURS
        and profit_pct >= LONG_HOLD_MIN_PROFIT_PCT
        and _momentum_fading(analysis)
    ):
        if hold_age_hours >= LONG_HOLD_STRICT_HOURS:
            stabilize_mult *= 0.45
            pullback_mult *= 0.72
            force_arm = True
            signals.append(f"pitkä pito {hold_age_hours:.1f} h + hiipuva 1h/flow")
        else:
            stabilize_mult *= 0.65
            pullback_mult *= 0.82
            force_arm = True
            signals.append(f"pito {hold_age_hours:.1f} h + hiipuva 1h/flow")

    stabilize_ms = max(
        STABILIZE_WAIT_MIN_MS,
        int(STABILIZE_WAIT_MS * max(0.25, min(1.5, stabilize_mult))),
    )
    pullback_mult = max(0.55, min(1.35, pullback_mult))

    return {
        "stabilize_ms": stabilize_ms,
        "pullback_mult": pullback_mult,
        "force_arm": force_arm,
        "force_sell": force_sell,
        "signals": signals,
    }


def update_profit_sell(
    states: dict[str, dict[str, Any]],
    symbol: str,
    current_price: float,
    avg_price: float,
    now_ms: int | None = None,
    atr_pct: float | None = None,
    profit_take_config: dict[str, Any] | None = None,
    analysis: dict[str, Any] | None = None,
    exit_learned: dict[str, Any] | None = None,
    hold_age_hours: float | None = None,
    is_major: bool = False,
    defense_regime: str | None = None,
) -> dict[str, Any]:
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    cfg = _scaled_config(profit_take_config)
    state = dict(states.get(symbol) or default_watch_state())
    profit_pct = ((current_price - avg_price) / avg_price) * 100 if avg_price else 0
    # Regime Core: majoreilla myöhempi arm + leveämpi trail (ei bearissä).
    major_wide = bool(is_major and (defense_regime or "") != "bear")
    skip_fade = major_wide
    trigger_pct = _trigger_pct(atr_pct, cfg, is_major=major_wide)
    early_mult, early_signals = (
        (1.0, [])
        if skip_fade
        else long_hold_trigger_mult(analysis, hold_age_hours, profit_pct)
    )
    if early_mult < 1.0:
        trigger_pct *= early_mult
    pullback_threshold = _pullback_threshold_pct(atr_pct, cfg, is_major=major_wide)
    covers_cost = profit_pct > ROUND_TRIP_COST_PCT
    partial_policy = (
        {
            "skip_partial": False,
            "trigger_mult": 1.0,
            "fraction_mult": 1.0,
            "arm_remainder": False,
            "signals": [],
        }
        if skip_fade
        else long_hold_partial_policy(analysis, hold_age_hours, profit_pct)
    )
    partial_base = (
        MAJOR_PARTIAL_TAKE_TRIGGER_PCT if major_wide else PARTIAL_TAKE_TRIGGER_PCT
    )
    partial_trigger = partial_base * float(cfg.get("partial_trigger_scale", 1.0))
    if float(partial_policy.get("trigger_mult") or 1.0) < 1.0:
        partial_trigger *= float(partial_policy["trigger_mult"])
    partial_fraction = min(
        LONG_HOLD_PARTIAL_FRACTION_CAP if partial_policy.get("arm_remainder") else 0.9,
        max(
            0.1,
            PARTIAL_TAKE_FRACTION
            * float(cfg.get("partial_fraction_scale", 1.0))
            * float(partial_policy.get("fraction_mult") or 1.0),
        ),
    )
    skip_partial = bool(partial_policy.get("skip_partial"))
    stale_hours = (
        MAJOR_FORCE_EXIT_ARMED_STALE_HOURS
        if major_wide
        else FORCE_EXIT_ARMED_STALE_HOURS
    )

    if (
        cfg.get("partial_enabled", True)
        and not skip_partial
        and not state.get("tier1Taken")
        and profit_pct >= partial_trigger
        and covers_cost
    ):
        state["tier1Taken"] = True
        if not state["active"]:
            state["active"] = True
            state["peakPrice"] = current_price
            state["peakTime"] = now
        # Pitkä pito + fade: loppu heti trailing-valmiuteen (ei 180 s odotusta)
        state["armed"] = bool(partial_policy.get("arm_remainder"))
        state["prevPrice"] = current_price
        states[symbol] = state
        partial_signals = list(partial_policy.get("signals") or [])
        signal_note = f" ({', '.join(partial_signals)})" if partial_signals else ""
        return {
            "shouldSell": True,
            "sellFraction": partial_fraction,
            "profitPct": profit_pct,
            "reason": (
                f"Voitto +{profit_pct:.1f} % — kotiutetaan {partial_fraction * 100:.0f} % "
                f"(porras 1), loppu jää trailing-stopille nousua varten{signal_note}"
            ),
            "status": "tier1",
            "statusText": (
                f"+{profit_pct:.1f} % — kotiutettu {partial_fraction * 100:.0f} %, "
                f"loppu trailaten"
            ),
            "state": state,
            "secondsLeft": 0,
            "peakPrice": state["peakPrice"],
            "pullbackPct": 0.0,
            "exitSetup": (exit_learned or {}).get("exit_setup"),
            "exitSignals": partial_signals,
        }

    # ≥4 h + fade: merkitse tier1Taken heti (sama kynnys kuin skip_partial),
    # jotta Gemini-osamyynti ei pääse väliin ennen trailingia.
    if skip_partial and not state.get("tier1Taken"):
        state["tier1Taken"] = True
        for sig in partial_policy.get("signals") or []:
            if sig not in early_signals:
                early_signals.append(sig)

    if profit_pct < trigger_pct and not state.get("armed"):
        if state["active"] and not state["armed"]:
            tier1_taken = state.get("tier1Taken", False)
            state = default_watch_state()
            state["tier1Taken"] = tier1_taken
        state["prevPrice"] = current_price
        states[symbol] = state
        return {
            "shouldSell": False,
            "sellFraction": 1.0,
            "profitPct": profit_pct,
            "status": "below_trigger",
            "statusText": f"Voitto {profit_pct:.1f} % — odotetaan +{trigger_pct:.1f} %",
            "state": state,
            "secondsLeft": 0,
        }

    if not state["active"]:
        state["active"] = True
        state["peakPrice"] = current_price
        state["peakTime"] = now
        state["armed"] = False
    elif current_price > state["peakPrice"]:
        state["peakPrice"] = current_price
        state["peakTime"] = now
        state["armed"] = False

    elapsed = now - state["peakTime"]
    peak = state["peakPrice"]
    pullback_pct = ((peak - current_price) / peak) * 100 if peak else 0

    peak_adj = compute_peak_exit_adjustments(
        analysis,
        profit_pct=profit_pct,
        elapsed_ms=elapsed,
        pullback_pct=pullback_pct,
        learned=exit_learned,
        hold_age_hours=hold_age_hours,
        skip_long_hold_fade=skip_fade,
    )
    stabilize_ms = int(peak_adj["stabilize_ms"])
    pullback_threshold *= float(peak_adj["pullback_mult"])
    below_trigger_armed = bool(state.get("armed") and profit_pct < trigger_pct)
    seconds_left = max(0, int((stabilize_ms - elapsed + 999) / 1000))

    if peak_adj.get("force_arm") or elapsed >= stabilize_ms:
        state["armed"] = True

    should_sell = False
    reason = ""
    exit_signals = list(peak_adj.get("signals") or [])
    for sig in early_signals:
        if sig not in exit_signals:
            exit_signals.append(sig)
    if (
        peak_adj.get("force_sell")
        and peak > 0
        and covers_cost
        and (not below_trigger_armed or pullback_pct >= pullback_threshold)
        and (
            pullback_pct >= FAST_DUMP_PULLBACK_PCT
            or any("leveä spread" in s for s in exit_signals)
        )
    ):
        should_sell = True
        reason = (
            f"Voitto +{profit_pct:.1f} % — nopea lasku huipusta {peak:.2f} € "
            f"(-{pullback_pct:.2f} %) → realisoidaan voitto"
        )
    elif state["armed"] and peak > 0 and pullback_pct >= pullback_threshold and covers_cost:
        should_sell = True
        signal_note = f" ({', '.join(exit_signals)})" if exit_signals else ""
        reason = (
            f"Voitto +{profit_pct:.1f} % — nousu tasaantui (huippu {peak:.2f} €), "
            f"trailing-stop -{pullback_pct:.2f} % huipusta (raja {pullback_threshold:.2f} %) "
            f"→ realisoidaan voitto{signal_note}"
        )
    elif (
        stale_hours > 0
        and state["armed"]
        and peak > 0
        and covers_cost
        and profit_pct >= LONG_HOLD_MIN_PROFIT_PCT
        and elapsed >= int(stale_hours * 3600 * 1000)
        and pullback_pct < pullback_threshold
    ):
        # Matala volatiliteetti: hinta jää huipulle → trailing ei koskaan laukea.
        # Majoreilla stale_hours=0 (Regime Core) — ei pakkomyyntiä.
        should_sell = True
        stale_h = elapsed / 3_600_000
        exit_signals.append(f"trailing vanhentunut {stale_h:.0f} h")
        reason = (
            f"Voitto +{profit_pct:.1f} % — trailing vanhentunut {stale_h:.0f} h "
            f"huipusta ilman −{pullback_threshold:.2f} % laskua "
            f"(nyt −{pullback_pct:.2f} %) → realisoidaan voitto"
        )

    state["prevPrice"] = current_price
    states[symbol] = state

    if current_price >= peak and not state["armed"]:
        status_text = (
            f"+{profit_pct:.1f} % — nousuputki jatkuu (huippu {peak:.2f} €), pidetään"
        )
        status = "uptrend"
    elif not state["armed"]:
        status_text = (
            f"+{profit_pct:.1f} % — odotetaan tasaantumista {seconds_left}s "
            f"(huippu {peak:.2f} €)"
        )
        status = "waiting"
    elif pullback_pct < pullback_threshold:
        status_text = (
            f"+{profit_pct:.1f} % — tasaantunut, trailing-stop "
            f"-{pullback_threshold:.2f} % huipusta (nyt -{pullback_pct:.2f} %)"
        )
        status = "armed"
    else:
        status_text = f"+{profit_pct:.1f} % — valmis myyntiin"
        status = "ready"

    return {
        "shouldSell": should_sell,
        "sellFraction": 1.0,
        "profitPct": profit_pct,
        "reason": reason,
        "status": status,
        "statusText": status_text,
        "state": state,
        "secondsLeft": 0 if state["armed"] else seconds_left,
        "peakPrice": peak,
        "pullbackPct": round(pullback_pct, 3),
        "exitSetup": (exit_learned or {}).get("exit_setup"),
        "exitSignals": exit_signals,
    }
