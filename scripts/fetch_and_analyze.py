#!/usr/bin/env python3
"""
PitchPulse HK — Automated Football Data & Over/Under Analytics Pipeline
Fetches live HKJC fixtures and 4 core O/U markets (FHL, HIL, FCH, CHL),
enriches with recent HKJC historic goals & corners results, runs Gemini AI
analysis (with quantitative fallback), updates dashboard JSONs, and sends
Discord webhook alerts.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hkjc_queries import FOOTBALL_MATCHES_QUERY, HISTORIC_MATCHES_QUERY

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "leagues.json"
DATA_DIR = ROOT_DIR / "data"
LATEST_PATH = DATA_DIR / "latest.json"
HISTORY_PATH = DATA_DIR / "history.json"
STATE_PATH = DATA_DIR / "state.json"

HKJC_GRAPHQL_URL = "https://info.cld.hkjc.com/graphql/base/"
HKT = timezone(timedelta(hours=8))
CORE_MARKETS = ["FHL", "HIL", "FCH", "CHL"]
CONTEXT_MARKETS = ["HAD", "HDC", "HHA"]
MARKET_LABELS = {
    "FHL": "半場入球大細",
    "HIL": "全場入球大細",
    "FCH": "半場角球大細",
    "CHL": "全場角球大細",
}
MARKET_SHORT = {
    "FHL": "半入球",
    "HIL": "全入球",
    "FCH": "半角球",
    "CHL": "全角球",
}


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def hkjc_post(operation_name: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(
        {"operationName": operation_name, "variables": variables, "query": query}
    ).encode("utf-8")
    req = urllib.request.Request(
        HKJC_GRAPHQL_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (PitchPulseHK/1.0)",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))
        if data.get("errors"):
            print(f"[WARN] HKJC GraphQL errors ({operation_name}): {data['errors']}", file=sys.stderr)
        return data


def parse_line_value(condition: str) -> float | None:
    if not condition:
        return None
    clean = str(condition).strip().replace("[", "").replace("]", "")
    if "/" in clean:
        parts = []
        for p in clean.split("/"):
            try:
                parts.append(float(p.strip()))
            except ValueError:
                return None
        return round(sum(parts) / len(parts), 2) if parts else None
    try:
        return float(clean)
    except ValueError:
        return None


def parse_float(val: Any) -> float | None:
    try:
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def fair_probs(high_odds: float | None, low_odds: float | None) -> tuple[float | None, float | None, float | None]:
    if not high_odds or not low_odds:
        return None, None, None
    ih = 1.0 / high_odds
    il = 1.0 / low_odds
    total = ih + il
    if total <= 0:
        return None, None, None
    return round((ih / total) * 100, 1), round((il / total) * 100, 1), round((total - 1.0) * 100, 2)


def league_tier(tournament_ch: str, tournament_en: str, config: dict[str, Any]) -> tuple[int, str]:
    hay = f"{tournament_ch} {tournament_en}".lower()
    for lg in config.get("priority_leagues", []):
        for kw in lg.get("keywords", []):
            if kw.lower() in hay:
                return int(lg.get("tier", 3)), lg.get("name_ch", tournament_ch)
    return 3, tournament_ch or tournament_en or "其他賽事"


def fair_probs_3way(h: float | None, d: float | None, a: float | None) -> tuple[float | None, float | None, float | None]:
    if not h or not d or not a:
        return None, None, None
    ih, id_, ia = 1.0 / h, 1.0 / d, 1.0 / a
    tot = ih + id_ + ia
    if tot <= 0:
        return None, None, None
    return round(ih / tot * 100, 1), round(id_ / tot * 100, 1), round(ia / tot * 100, 1)


def fetch_live_matches(odds_types: list[str] | None = None) -> list[dict[str, Any]]:
    types = odds_types or CORE_MARKETS
    variables = {
        "fbOddsTypes": types,
        "fbOddsTypesM": types,
        "startDate": None,
        "endDate": None,
        "tournIds": None,
        "matchIds": None,
        "featuredMatchesOnly": False,
        "frontEndIds": None,
        "earlySettlementOnly": False,
        "showAllMatch": False,
        "startIndex": None,
        "endIndex": None,
    }
    resp = hkjc_post("matchList", FOOTBALL_MATCHES_QUERY, variables)
    return (resp.get("data") or {}).get("matches") or []


def parse_context_pools(raw: dict[str, Any]) -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    for pool in raw.get("foPools") or []:
        code = pool.get("oddsType")
        lines = pool.get("lines") or []
        if not lines:
            continue
        main_line = next((ln for ln in lines if ln.get("main")), lines[0])
        cond = str(main_line.get("condition") or "").strip()
        combs = {str(c.get("str") or "").upper(): parse_float(c.get("currentOdds")) for c in main_line.get("combinations") or []}
        if code == "HAD":
            hp, dp, ap = fair_probs_3way(combs.get("H"), combs.get("D"), combs.get("A"))
            ctx["HAD"] = {
                "home_odds": combs.get("H"),
                "draw_odds": combs.get("D"),
                "away_odds": combs.get("A"),
                "home_prob": hp,
                "draw_prob": dp,
                "away_prob": ap,
            }
        elif code == "HDC":
            ctx["HDC"] = {
                "line": cond,
                "line_value": parse_line_value(cond),
                "home_odds": combs.get("H"),
                "away_odds": combs.get("A"),
            }
        elif code == "HHA":
            ctx["HHA"] = {
                "line": cond,
                "home_odds": combs.get("H"),
                "draw_odds": combs.get("D"),
                "away_odds": combs.get("A"),
            }
    return ctx


def build_market_signals(
    markets: dict[str, dict[str, Any]],
    context: dict[str, Any],
    goals_ratio: float | None,
    corners_ratio: float | None,
) -> list[str]:
    signals: list[str] = []
    had = context.get("HAD") or {}
    hdc = context.get("HDC") or {}
    hdc_v = hdc.get("line_value")
    hil_v = (markets.get("HIL") or {}).get("line_value")
    chl_v = (markets.get("CHL") or {}).get("line_value")

    hp, dp, ap = had.get("home_prob"), had.get("draw_prob"), had.get("away_prob")
    fav_prob = max([p for p in (hp, ap) if p is not None], default=None)

    if (hdc_v is not None and abs(hdc_v) >= 1.25) or (fav_prob is not None and fav_prob >= 62.0):
        side = "主隊" if (hp or 0) >= (ap or 0) else "客隊"
        signals.append(f"強弱壓迫局（{side}優勢），弱隊低位防守易帶動角球（留意 FCH/CHL 偏大）")
        if hil_v is not None and hil_v <= 2.5:
            signals.append("深盤配低入球線：市場防範小勝零封格局（如 1:0 / 2:0）")

    if hdc_v is not None and abs(hdc_v) <= 0.5 and hil_v is not None and hil_v >= 3.0:
        signals.append("開放對攻訊號：讓球貼近但入球線偏高（≥3.0）")

    if hdc_v is not None and abs(hdc_v) <= 0.25 and dp is not None and dp >= 28.0:
        signals.append(f"均勢膠著局（和局去水機率 {dp:.1f}%），留意上半場試探（FHL 偏細）")

    if goals_ratio is not None and goals_ratio >= 0.52:
        signals.append(f"半/全入球線比 {goals_ratio:.2f} 偏高，早段入球空間大")
    if corners_ratio is not None and corners_ratio >= 0.49:
        signals.append(f"半/全角球線比 {corners_ratio:.2f} 偏高，上半場邊路壓迫強")
    if chl_v is not None and chl_v >= 10.5:
        signals.append(f"角球預期偏高（CHL 中位線 {chl_v}）")

    return signals


def fetch_recent_results(days: int = 14) -> dict[str, dict[str, Any]]:
    """Aggregate recent FT goals & corners per team ID from HKJC historic results."""
    now_hkt = datetime.now(HKT)
    start = (now_hkt - timedelta(days=days)).strftime("%Y-%m-%d")
    end = now_hkt.strftime("%Y-%m-%d")
    stats: dict[str, dict[str, list[float]]] = defaultdict(
        lambda: {"goals_total": [], "corners_total": [], "ht_goals_total": [], "ht_corners_total": []}
    )

    # HKJC matchResult caps page size at 20 items per call
    for start_idx in range(1, 161, 20):
        variables = {
            "startDate": start,
            "endDate": end,
            "startIndex": start_idx,
            "endIndex": start_idx + 19,
            "teamId": None,
        }
        try:
            resp = hkjc_post("matchResults", HISTORIC_MATCHES_QUERY, variables)
        except Exception as exc:
            print(f"[WARN] Historic results chunk {start_idx} failed: {exc}", file=sys.stderr)
            break
        matches = (resp.get("data") or {}).get("matches") or []
        if not matches:
            break
        for m in matches:
            home_id = (m.get("homeTeam") or {}).get("id")
            away_id = (m.get("awayTeam") or {}).get("id")
            if not home_id or not away_id:
                continue
            results = m.get("results") or []
            ft_goals = None
            ht_goals = None
            ft_corners = None
            ht_corners = None
            for r in results:
                stage = int(r.get("stageId") or 0)
                rtype = int(r.get("resultType") or 0)
                h_res = r.get("homeResult")
                a_res = r.get("awayResult")
                if h_res is None or a_res is None:
                    continue
                try:
                    total = float(h_res) + float(a_res)
                except (TypeError, ValueError):
                    continue
                if total < 0:
                    continue
                if rtype == 1:  # Goals
                    if stage == 3:
                        ht_goals = total
                    elif stage == 5:
                        ft_goals = total
                elif rtype == 2:  # Corners
                    if stage == 3:
                        ht_corners = total
                    elif stage == 5:
                        ft_corners = total
            for tid in (home_id, away_id):
                if ft_goals is not None:
                    stats[tid]["goals_total"].append(ft_goals)
                if ht_goals is not None:
                    stats[tid]["ht_goals_total"].append(ht_goals)
                if ft_corners is not None:
                    stats[tid]["corners_total"].append(ft_corners)
                if ht_corners is not None:
                    stats[tid]["ht_corners_total"].append(ht_corners)
        if len(matches) < 20:
            break

    summary: dict[str, dict[str, Any]] = {}
    for tid, d in stats.items():
        summary[tid] = {
            "sample_goals": len(d["goals_total"]),
            "avg_ft_goals": round(sum(d["goals_total"]) / len(d["goals_total"]), 2) if d["goals_total"] else None,
            "avg_ht_goals": round(sum(d["ht_goals_total"]) / len(d["ht_goals_total"]), 2) if d["ht_goals_total"] else None,
            "sample_corners": len(d["corners_total"]),
            "avg_ft_corners": round(sum(d["corners_total"]) / len(d["corners_total"]), 2) if d["corners_total"] else None,
            "avg_ht_corners": round(sum(d["ht_corners_total"]) / len(d["ht_corners_total"]), 2) if d["ht_corners_total"] else None,
        }
    return summary


def format_hkt_time(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(HKT)
        return dt.strftime("%m/%d %H:%M")
    except Exception:
        return iso_str


def normalize_match(
    raw: dict[str, Any],
    team_stats: dict[str, dict[str, Any]],
    config: dict[str, Any],
    context_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    home = raw.get("homeTeam") or {}
    away = raw.get("awayTeam") or {}
    tourn = raw.get("tournament") or {}
    tier, tier_label = league_tier(tourn.get("name_ch", ""), tourn.get("name_en", ""), config)

    markets: dict[str, dict[str, Any]] = {}
    for pool in raw.get("foPools") or []:
        code = pool.get("oddsType")
        if code not in CORE_MARKETS:
            continue
        lines = pool.get("lines") or []
        if not lines:
            continue
        main_line = next((ln for ln in lines if ln.get("main")), lines[0])
        cond = str(main_line.get("condition") or "").strip()
        line_val = parse_line_value(cond)
        high_odds = None
        low_odds = None
        for comb in main_line.get("combinations") or []:
            cstr = str(comb.get("str") or "").upper()
            odds = parse_float(comb.get("currentOdds"))
            if cstr in ("H", "HI", "HIGH", "O", "OVER"):
                high_odds = odds
            elif cstr in ("L", "LO", "LOW", "U", "UNDER"):
                low_odds = odds
        hp, lp, overround = fair_probs(high_odds, low_odds)
        markets[code] = {
            "line": cond,
            "line_value": line_val,
            "high_odds": high_odds,
            "low_odds": low_odds,
            "high_prob": hp,
            "low_prob": lp,
            "overround": overround,
            "inplay": bool(pool.get("inplay")),
            "alt_lines_count": len(lines),
        }

    # HT / FT ratios
    fhl_v = (markets.get("FHL") or {}).get("line_value")
    hil_v = (markets.get("HIL") or {}).get("line_value")
    fch_v = (markets.get("FCH") or {}).get("line_value")
    chl_v = (markets.get("CHL") or {}).get("line_value")

    goals_ratio = round(fhl_v / hil_v, 2) if (fhl_v and hil_v and hil_v > 0) else None
    corners_ratio = round(fch_v / chl_v, 2) if (fch_v and chl_v and chl_v > 0) else None

    fid = raw.get("frontEndId") or raw.get("id")
    context = (context_map or {}).get(fid, {})
    market_signals = build_market_signals(markets, context, goals_ratio, corners_ratio)

    # Enrich with historic team averages
    hs = team_stats.get(home.get("id", ""), {})
    as_ = team_stats.get(away.get("id", ""), {})

    def combine_avg(key: str) -> tuple[float | None, int]:
        vals = [x for x in (hs.get(key), as_.get(key)) if x is not None]
        n = int(hs.get("sample_goals" if "goals" in key else "sample_corners", 0)) + int(
            as_.get("sample_goals" if "goals" in key else "sample_corners", 0)
        )
        if not vals:
            return None, 0
        return round(sum(vals) / len(vals), 2), n

    proj_ft_goals, n_goals = combine_avg("avg_ft_goals")
    proj_ht_goals, _ = combine_avg("avg_ht_goals")
    proj_ft_corners, n_corners = combine_avg("avg_ft_corners")
    proj_ht_corners, _ = combine_avg("avg_ht_corners")

    goals_delta = round(proj_ft_goals - hil_v, 2) if (proj_ft_goals is not None and hil_v is not None) else None
    corners_delta = round(proj_ft_corners - chl_v, 2) if (proj_ft_corners is not None and chl_v is not None) else None

    rr = raw.get("runningResult")
    live_info = None
    if rr and (rr.get("homeScore") is not None or rr.get("corner") is not None):
        live_info = {
            "home_score": rr.get("homeScore"),
            "away_score": rr.get("awayScore"),
            "corners": rr.get("corner"),
            "home_corners": rr.get("homeCorner"),
            "away_corners": rr.get("awayCorner"),
        }

    match = {
        "id": raw.get("id"),
        "front_end_id": fid,
        "kickoff_iso": raw.get("kickOffTime") or "",
        "kickoff_hkt": format_hkt_time(raw.get("kickOffTime") or ""),
        "status": raw.get("status") or "",
        "tier": tier,
        "tier_label": tier_label,
        "tournament_ch": tourn.get("name_ch") or tourn.get("name_en") or "",
        "tournament_en": tourn.get("name_en") or "",
        "home_ch": home.get("name_ch") or home.get("name_en") or "",
        "home_en": home.get("name_en") or "",
        "away_ch": away.get("name_ch") or away.get("name_en") or "",
        "away_en": away.get("name_en") or "",
        "markets": markets,
        "context": context,
        "market_signals": market_signals,
        "metrics": {
            "goals_ht_ft_ratio": goals_ratio,
            "corners_ht_ft_ratio": corners_ratio,
            "proj_ft_goals": proj_ft_goals,
            "proj_ht_goals": proj_ht_goals,
            "proj_ft_corners": proj_ft_corners,
            "proj_ht_corners": proj_ht_corners,
            "sample_goals": n_goals,
            "sample_corners": n_corners,
            "goals_delta": goals_delta,
            "corners_delta": corners_delta,
        },
        "live": live_info,
    }
    match["analysis"] = build_match_analysis(match)
    return match


def build_match_analysis(m: dict[str, Any]) -> dict[str, Any]:
    """Generate structured per-match analysis covering all 4 core O/U markets."""
    mk = m.get("markets") or {}
    mt = m.get("metrics") or {}
    ctx = m.get("context") or {}
    had = ctx.get("HAD") or {}
    hdc = ctx.get("HDC") or {}
    sigs = m.get("market_signals") or []

    recs: dict[str, dict[str, Any]] = {}
    for code in CORE_MARKETS:
        info = mk.get(code)
        if not info or not info.get("high_odds") or not info.get("low_odds"):
            continue
        hp = info.get("high_prob") or 50.0
        lp = info.get("low_prob") or 50.0
        skew = abs(hp - lp)
        direction = "大" if hp >= lp else "細"
        odds = info["high_odds"] if direction == "大" else info["low_odds"]
        fair = hp if direction == "大" else lp
        reasons: list[str] = [f"去水 {fair:.1f}%"]
        score = skew

        if code == "HIL" and mt.get("goals_delta") is not None and abs(mt["goals_delta"]) >= 0.35:
            if mt["goals_delta"] > 0:
                direction, odds, fair = "大", info["high_odds"], hp
                reasons = [f"近況均 {mt['proj_ft_goals']} 球 > 中位線 {info['line']}"]
            else:
                direction, odds, fair = "細", info["low_odds"], lp
                reasons = [f"近況均 {mt['proj_ft_goals']} 球 < 中位線 {info['line']}"]
            score += abs(mt["goals_delta"]) * 10
        elif code == "FHL":
            ht_g = mt.get("proj_ht_goals")
            lv = info.get("line_value")
            if ht_g is not None and lv is not None and abs(ht_g - lv) >= 0.35:
                if ht_g > lv:
                    direction, odds, fair = "大", info["high_odds"], hp
                    reasons = [f"近況半場均 {ht_g} 球 > {info['line']}"]
                else:
                    direction, odds, fair = "細", info["low_odds"], lp
                    reasons = [f"近況半場均 {ht_g} 球 < {info['line']}"]
                score += abs(ht_g - lv) * 10
            elif mt.get("goals_ht_ft_ratio") is not None:
                ratio = mt["goals_ht_ft_ratio"]
                if ratio >= 0.52:
                    reasons.append(f"半/全線比 {ratio:.2f} 偏高")
                    score += 6
                elif ratio <= 0.41:
                    reasons.append(f"半/全線比 {ratio:.2f} 偏低")
                    score += 5
        elif code == "CHL" and mt.get("corners_delta") is not None and abs(mt["corners_delta"]) >= 0.8:
            if mt["corners_delta"] > 0:
                direction, odds, fair = "大", info["high_odds"], hp
                reasons = [f"近況均 {mt['proj_ft_corners']} 角 > 中位線 {info['line']}"]
            else:
                direction, odds, fair = "細", info["low_odds"], lp
                reasons = [f"近況均 {mt['proj_ft_corners']} 角 < 中位線 {info['line']}"]
            score += abs(mt["corners_delta"]) * 4
        elif code == "FCH":
            ht_c = mt.get("proj_ht_corners")
            lv = info.get("line_value")
            if ht_c is not None and lv is not None and abs(ht_c - lv) >= 0.6:
                if ht_c > lv:
                    direction, odds, fair = "大", info["high_odds"], hp
                    reasons = [f"近況半場均 {ht_c} 角 > {info['line']}"]
                else:
                    direction, odds, fair = "細", info["low_odds"], lp
                    reasons = [f"近況半場均 {ht_c} 角 < {info['line']}"]
                score += abs(ht_c - lv) * 6
            elif mt.get("corners_ht_ft_ratio") is not None:
                ratio = mt["corners_ht_ft_ratio"]
                if ratio >= 0.49:
                    reasons.append(f"半/全角比 {ratio:.2f} 偏高")
                    score += 6
                elif ratio <= 0.42:
                    reasons.append(f"半/全角比 {ratio:.2f} 偏低")
                    score += 5

        confidence = "HIGH" if score >= 18 else ("MEDIUM" if score >= 10 else "WATCH")
        recs[code] = {
            "market": code,
            "market_ch": MARKET_LABELS[code],
            "line": info["line"],
            "direction": direction,
            "odds": odds,
            "fair_prob": fair,
            "confidence": confidence,
            "reason": "；".join(reasons),
        }

    summary_parts: list[str] = []
    if hdc.get("line"):
        summary_parts.append(f"讓球線 [{hdc['line']}]")
    if had.get("home_prob") is not None:
        summary_parts.append(f"主客和去水機率 {had['home_prob']}% / {had['draw_prob']}% / {had['away_prob']}%")
    if sigs:
        summary_parts.append(sigs[0])
    if mt.get("proj_ft_goals") is not None or mt.get("proj_ft_corners") is not None:
        g_txt = f"{mt['proj_ft_goals']} 球" if mt.get("proj_ft_goals") is not None else "—"
        c_txt = f"{mt['proj_ft_corners']} 角" if mt.get("proj_ft_corners") is not None else "—"
        summary_parts.append(f"近14日均線 {g_txt} / {c_txt}")

    return {
        "summary": "｜".join(summary_parts) if summary_parts else "已整合四大盤口中位線與去水隱含機率作參考。",
        "recommendations": recs,
    }


def detect_shifts(
    matches: list[dict[str, Any]],
    prev_state: dict[str, Any],
    alert_rules: dict[str, Any],
) -> list[dict[str, Any]]:
    prev_lines = prev_state.get("lines") or {}
    line_thr = float(alert_rules.get("line_move_threshold", 0.5))
    odds_thr = float(alert_rules.get("odds_move_threshold", 0.12))
    shifts: list[dict[str, Any]] = []

    for m in matches:
        fid = m["front_end_id"]
        old_m = prev_lines.get(fid)
        if not old_m:
            continue
        for code, mk in m["markets"].items():
            old_mk = old_m.get(code)
            if not old_mk:
                continue
            lv_new = mk.get("line_value")
            lv_old = old_mk.get("line_value")
            if lv_new is not None and lv_old is not None and abs(lv_new - lv_old) >= line_thr:
                shifts.append(
                    {
                        "front_end_id": fid,
                        "match": f"{m['home_ch']} vs {m['away_ch']}",
                        "market": code,
                        "market_ch": MARKET_LABELS[code],
                        "type": "LINE_MOVE",
                        "detail": f"中位線 {old_mk.get('line')} → {mk.get('line')}",
                    }
                )
            else:
                ho_new, ho_old = mk.get("high_odds"), old_mk.get("high_odds")
                lo_new, lo_old = mk.get("low_odds"), old_mk.get("low_odds")
                if ho_new and ho_old and abs(ho_new - ho_old) >= odds_thr:
                    shifts.append(
                        {
                            "front_end_id": fid,
                            "match": f"{m['home_ch']} vs {m['away_ch']}",
                            "market": code,
                            "market_ch": MARKET_LABELS[code],
                            "type": "ODDS_MOVE",
                            "detail": f"大 {ho_old:.2f} → {ho_new:.2f}",
                        }
                    )
                elif lo_new and lo_old and abs(lo_new - lo_old) >= odds_thr:
                    shifts.append(
                        {
                            "front_end_id": fid,
                            "match": f"{m['home_ch']} vs {m['away_ch']}",
                            "market": code,
                            "market_ch": MARKET_LABELS[code],
                            "type": "ODDS_MOVE",
                            "detail": f"細 {lo_old:.2f} → {lo_new:.2f}",
                        }
                    )
    return shifts


def build_rule_based_report(matches: list[dict[str, Any]], shifts: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic quantitative fallback report when GEMINI_API_KEY is unset."""
    hil_lines = [m["markets"]["HIL"]["line_value"] for m in matches if m["markets"].get("HIL", {}).get("line_value")]
    chl_lines = [m["markets"]["CHL"]["line_value"] for m in matches if m["markets"].get("CHL", {}).get("line_value")]
    avg_hil = round(sum(hil_lines) / len(hil_lines), 2) if hil_lines else 0
    avg_chl = round(sum(chl_lines) / len(chl_lines), 2) if chl_lines else 0

    if avg_hil >= 2.85 or avg_chl >= 10.0:
        tempo = "high-tempo"
        tempo_label = "偏快節奏 / 入球及角球預期較高"
    elif avg_hil <= 2.35 and avg_chl <= 9.2:
        tempo = "low-tempo"
        tempo_label = "偏保守節奏 / 細盤結構偏多"
    else:
        tempo = "balanced"
        tempo_label = "均衡節奏 / 聚焦個別盤口偏差"

    # Score candidate picks from HT/FT ratios, implied probability skew & historic deltas
    candidates: list[tuple[float, dict[str, Any]]] = []
    for m in matches:
        mk = m["markets"]
        mt = m["metrics"]
        for code in CORE_MARKETS:
            info = mk.get(code)
            if not info or not info.get("high_odds") or not info.get("low_odds"):
                continue
            hp = info["high_prob"] or 50.0
            lp = info["low_prob"] or 50.0
            skew = abs(hp - lp)
            direction = "大" if hp >= lp else "細"
            odds = info["high_odds"] if direction == "大" else info["low_odds"]
            fair = hp if direction == "大" else lp

            score = skew
            reason_parts = [f"去水隱含機率 {fair:.1f}%"]
            if code == "HIL" and mt.get("goals_delta") is not None and abs(mt["goals_delta"]) >= 0.35:
                if mt["goals_delta"] > 0:
                    direction, odds, fair = "大", info["high_odds"], hp
                    reason_parts = [f"近況均總入球 {mt['proj_ft_goals']} 高於中位線 {info['line']}"]
                else:
                    direction, odds, fair = "細", info["low_odds"], lp
                    reason_parts = [f"近況均總入球 {mt['proj_ft_goals']} 低於中位線 {info['line']}"]
                score += abs(mt["goals_delta"]) * 12
            elif code == "CHL" and mt.get("corners_delta") is not None and abs(mt["corners_delta"]) >= 0.8:
                if mt["corners_delta"] > 0:
                    direction, odds, fair = "大", info["high_odds"], hp
                    reason_parts = [f"近況均總角球 {mt['proj_ft_corners']} 高於中位線 {info['line']}"]
                else:
                    direction, odds, fair = "細", info["low_odds"], lp
                    reason_parts = [f"近況均總角球 {mt['proj_ft_corners']} 低於中位線 {info['line']}"]
                score += abs(mt["corners_delta"]) * 5
            elif code == "FHL" and mt.get("goals_ht_ft_ratio") is not None:
                ratio = mt["goals_ht_ft_ratio"]
                if ratio >= 0.52:
                    reason_parts.append(f"半/全入球線比 {ratio:.2f} 偏高，市場預留早段入球空間")
                    score += 8
                elif ratio <= 0.41:
                    reason_parts.append(f"半/全入球線比 {ratio:.2f} 偏低，開局預期較試探")
                    score += 6
            elif code == "FCH" and mt.get("corners_ht_ft_ratio") is not None:
                ratio = mt["corners_ht_ft_ratio"]
                if ratio >= 0.49:
                    reason_parts.append(f"半/全角球線比 {ratio:.2f} 偏高，上半場邊路壓迫強")
                    score += 8
                elif ratio <= 0.42:
                    reason_parts.append(f"半/全角球線比 {ratio:.2f} 偏低")
                    score += 6

            ctx = m.get("context") or {}
            had = ctx.get("HAD") or {}
            hdc = ctx.get("HDC") or {}
            ctx_parts = []
            if hdc.get("line"):
                ctx_parts.append(f"讓球 [{hdc['line']}]")
            if had.get("home_prob") is not None:
                ctx_parts.append(f"主{had['home_prob']}%/和{had['draw_prob']}%/客{had['away_prob']}%")
            context_tag = " · ".join(ctx_parts)

            sigs = m.get("market_signals") or []
            if sigs and len(reason_parts) < 2:
                reason_parts.append(sigs[0])
                score += 4

            tier_bonus = 6 if m["tier"] == 1 else (3 if m["tier"] == 2 else 0)
            score += tier_bonus
            confidence = "HIGH" if score >= 22 else ("MEDIUM" if score >= 14 else "WATCH")
            candidates.append(
                (
                    score,
                    {
                        "front_end_id": m["front_end_id"],
                        "match": f"{m['home_ch']} vs {m['away_ch']}",
                        "tournament": m["tournament_ch"],
                        "kickoff_hkt": m["kickoff_hkt"],
                        "market": code,
                        "market_ch": MARKET_LABELS[code],
                        "line": info["line"],
                        "direction": direction,
                        "odds": odds,
                        "fair_prob": fair,
                        "context_tag": context_tag,
                        "confidence": confidence,
                        "thesis": "；".join(reason_parts),
                        "invalidation": "留意臨場正選輪換、早段紅牌或盃賽保守開局",
                    },
                )
            )

    candidates.sort(key=lambda x: x[0], reverse=True)
    # Two-pass diversification: guarantee all 4 pillars (FHL, HIL, FCH, CHL) appear first
    picks: list[dict[str, Any]] = []
    seen_match_market: set[tuple[str, str]] = set()
    market_counts: dict[str, int] = defaultdict(int)
    for target_market in CORE_MARKETS:
        for _, p in candidates:
            if p["market"] != target_market:
                continue
            key = (p["front_end_id"], p["market"])
            if key in seen_match_market:
                continue
            picks.append(p)
            seen_match_market.add(key)
            market_counts[p["market"]] += 1
            break
    for _, p in candidates:
        if len(picks) >= 8:
            break
        key = (p["front_end_id"], p["market"])
        if key in seen_match_market:
            continue
        if market_counts[p["market"]] >= 2:
            continue
        picks.append(p)
        seen_match_market.add(key)
        market_counts[p["market"]] += 1

    drivers = [
        f"今期馬會共有 {len(matches)} 場開售「半/全場入球及角球大細」參考賽事。",
        f"全場入球平均中位線為 {avg_hil:.2f} 球，全場角球平均中位線為 {avg_chl:.2f} 個（{tempo_label}）。",
    ]
    if shifts:
        top_s = shifts[0]
        drivers.append(f"偵測到 {len(shifts)} 項盤口異動，焦點：{top_s['match']} {top_s['market_ch']}（{top_s['detail']}）。")
    else:
        drivers.append("已整合 HAD / HDC / HHA 盤口數據交叉比對強弱差距、和局機率及半全場線位比例。")

    return {
        "source": "rule_based_quant",
        "tempo_outlook": tempo,
        "headline": f"PitchPulse HK 期次焦點：{len(matches)} 場馬會數據掃描（均線 {avg_hil:.2f} 球 / {avg_chl:.2f} 角）",
        "executive_summary": f"根據香港賽馬會最新 GraphQL 開售數據，目前共整理 {len(matches)} 場涵蓋半/全場入球與角球大細（FHL / HIL / FCH / CHL）的賽事。整體均線為 {avg_hil:.2f} 球及 {avg_chl:.2f} 個角球，屬「{tempo_label}」。以下重點篩選結合 HAD/HDC/HHA 盤口交叉訊號、去水隱含機率、半全場線位比例及近 14 日馬會賽果統計。",
        "key_drivers": drivers[:3],
        "picks": picks,
        "watchlist_notes": [
            "若要啟用深度戰術、陣容傷停及風格化 Gemini AI 報告，請於 GitHub Actions Secrets 設定 GEMINI_API_KEY。"
        ],
        "risk_watch": "以上內容僅供足球數據與統計分析參考，不構成任何財務或投注建議；請自行衡量風險。",
    }


def run_gemini_analysis(
    matches: list[dict[str, Any]],
    shifts: list[dict[str, Any]],
    api_key: str,
    model: str,
) -> dict[str, Any] | None:
    if not api_key:
        return None
    compact = []
    for m in matches[:18]:
        compact.append(
            {
                "id": m["front_end_id"],
                "league": m["tournament_ch"],
                "match": f"{m['home_ch']} vs {m['away_ch']}",
                "kickoff_hkt": m["kickoff_hkt"],
                "markets": {
                    k: {
                        "line": v["line"],
                        "high": v["high_odds"],
                        "low": v["low_odds"],
                        "high_prob": v["high_prob"],
                        "low_prob": v["low_prob"],
                    }
                    for k, v in m["markets"].items()
                },
                "context": m.get("context") or {},
                "market_signals": m.get("market_signals") or [],
                "metrics": m["metrics"],
            }
        )

    prompt = f"""你係 PitchPulse HK 專業足球數據分析員。請用繁體中文（香港球迷/分析師自然語氣，夾雜 FHL/HIL/FCH/CHL/HAD/HDC 等標準代號）分析以下來自香港賽馬會（HKJC）嘅真實賽事、大細線及盤口交叉數據。

嚴格規則：
1. 只可以引用下面 JSON 提供嘅真實數字、賠率、中位線、讓球線同賽果統計，絕對唔好虛構數據或球隊近況。
2. 主力分析四大項目：FHL（半場入球大細）、HIL（全場入球大細）、FCH（半場角球大細）、CHL（全場角球大細），並必須參考 HAD 主客和、HDC 讓球、HHA 及 market_signals 作交叉印證。picks 必須覆蓋晒全部四項（每項最少 1 場、共 4–8 場），唔可以偏重單一市場。
3. 項目名稱及內容避免使用 gamble / bet 等字眼，保持純數據分析角度。
4. 只輸出純 JSON，唔好加 markdown code fence。

盤口異動：
{json.dumps(shifts[:8], ensure_ascii=False)}

賽事數據：
{json.dumps(compact, ensure_ascii=False)}

請按以下 JSON schema 回覆：
{{
  "tempo_outlook": "high-tempo | balanced | low-tempo",
  "headline": "一句總結焦點",
  "executive_summary": "2-4 句整體賽程節奏與半/全場入球角球盤口結構",
  "key_drivers": ["重點1", "重點2", "重點3"],
  "picks": [
    {{
      "front_end_id": "FBxxxx",
      "match": "主隊 vs 客隊",
      "tournament": "聯賽名",
      "kickoff_hkt": "MM/DD HH:MM",
      "market": "FHL | HIL | FCH | CHL",
      "market_ch": "半場入球大細 | 全場入球大細 | 半場角球大細 | 全場角球大細",
      "line": "中位線",
      "direction": "大 | 細",
      "odds": 1.85,
      "fair_prob": 52.3,
      "confidence": "HIGH | MEDIUM | WATCH",
      "thesis": "簡潔數據論點（比例、去水機率或近況均線對比）",
      "invalidation": "風險/失效條件"
    }}
  ],
  "watchlist_notes": ["入球 vs 角球分歧觀察 1", "觀察 2"],
  "risk_watch": "風險提示及免責聲明"
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.35, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        text = res["candidates"][0]["content"]["parts"][0]["text"].strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        parsed = json.loads(text)
        parsed["source"] = f"gemini:{model}"
        return parsed
    except Exception as exc:
        print(f"[WARN] Gemini analysis failed, using fallback: {exc}", file=sys.stderr)
        return None


def send_discord_webhook(
    webhook_url: str,
    report: dict[str, Any],
    mode: str,
    shifts: list[dict[str, Any]],
    match_count: int,
    dashboard_url: str = "",
) -> bool:
    if not webhook_url:
        return False

    tempo_color = {
        "high-tempo": 0x10B981,  # emerald
        "balanced": 0x3B82F6,    # blue
        "low-tempo": 0xF59E0B,   # amber
    }.get(report.get("tempo_outlook", "balanced"), 0x3B82F6)

    tag = "🚨 盤口異動提示" if (mode == "check" and shifts) else ("📊 每日精選簡報" if mode == "daily" else "⏱️ 定時數據更新")

    goals_lines = []
    corners_lines = []
    for p in report.get("picks", [])[:8]:
        ctx_line = f"> 盤口參考：{p['context_tag']}\n" if p.get("context_tag") else ""
        line_str = (
            f"**{p['front_end_id']}** {p['match']} ({p['kickoff_hkt']})\n"
            f"> {p['market_ch']}：**{p['direction']} [{p['line']}]** @ `{p['odds']}` · 信心 `{p['confidence']}`\n"
            f"{ctx_line}"
            f"> _{p['thesis']}_"
        )
        if p.get("market") in ("FHL", "HIL"):
            goals_lines.append(line_str)
        else:
            corners_lines.append(line_str)

    fields = []
    if report.get("key_drivers"):
        fields.append(
            {
                "name": "🔑 焦點觀察",
                "value": "\n".join(f"• {d}" for d in report["key_drivers"][:3])[:1024],
                "inline": False,
            }
        )
    if goals_lines:
        fields.append(
            {
                "name": "⚽ 半/全場入球大細精選 (FHL / HIL)",
                "value": "\n\n".join(goals_lines)[:1024],
                "inline": False,
            }
        )
    if corners_lines:
        fields.append(
            {
                "name": "🚩 半/全場角球大細精選 (FCH / CHL)",
                "value": "\n\n".join(corners_lines)[:1024],
                "inline": False,
            }
        )
    if shifts:
        shift_txt = "\n".join(
            f"• **{s['front_end_id']}** {s['match']} · {s['market_ch']}：{s['detail']}"
            for s in shifts[:5]
        )
        fields.append({"name": "📈 偵測到的盤口異動", "value": shift_txt[:1024], "inline": False})

    embed: dict[str, Any] = {
        "title": f"{tag}｜{report.get('headline', 'PitchPulse HK')}",
        "description": report.get("executive_summary", "")[:2000],
        "color": tempo_color,
        "fields": fields,
        "footer": {
            "text": f"PitchPulse HK · 掃描 {match_count} 場 HKJC 賽事 · 僅供數據參考"
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if dashboard_url:
        embed["url"] = dashboard_url

    payload = json.dumps({"username": "PitchPulse HK", "embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "PitchPulseHK/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[WARN] Discord webhook push failed: {exc}", file=sys.stderr)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="PitchPulse HK fetcher & analyzer")
    parser.add_argument("--mode", choices=["daily", "hourly", "check"], default="daily")
    parser.add_argument("--force", action="store_true", help="Force full AI analysis & Discord push")
    parser.add_argument("--skip-history", action="store_true", help="Skip fetching 14-day historic results")
    parser.add_argument("--dry-run-discord", action="store_true", help="Do not send Discord webhooks")
    args = parser.parse_args()

    config = load_json(CONFIG_PATH, {})
    alert_rules = config.get("alert_rules", {})
    prev_state = load_json(STATE_PATH, {})
    history = load_json(HISTORY_PATH, [])

    print("[INFO] Fetching live HKJC fixtures & O/U pools (FHL/HIL/FCH/CHL)...")
    raw_matches = fetch_live_matches(CORE_MARKETS)
    print(f"[INFO] Retrieved {len(raw_matches)} raw HKJC matches.")

    print("[INFO] Fetching HKJC context pools (HAD/HDC/HHA) for cross-market analysis...")
    context_map: dict[str, dict[str, Any]] = {}
    try:
        raw_ctx = fetch_live_matches(CONTEXT_MARKETS)
        for cm in raw_ctx:
            fid = cm.get("frontEndId") or cm.get("id")
            if fid:
                context_map[fid] = parse_context_pools(cm)
        print(f"[INFO] Parsed HAD/HDC/HHA context for {len(context_map)} matches.")
    except Exception as exc:
        print(f"[WARN] Context pool fetch failed (continuing with O/U only): {exc}", file=sys.stderr)

    team_stats: dict[str, dict[str, Any]] = {}
    if not args.skip_history:
        days = int(alert_rules.get("recent_days_history", 14))
        print(f"[INFO] Fetching recent {days}-day HKJC results for goals/corners baseline...")
        team_stats = fetch_recent_results(days=days)
        print(f"[INFO] Aggregated historic totals for {len(team_stats)} teams.")

    matches = [normalize_match(m, team_stats, config, context_map=context_map) for m in raw_matches]
    # Keep matches that have at least one of the 4 core O/U markets
    matches = [m for m in matches if m["markets"]]
    # Sort by league tier then kickoff time
    matches.sort(key=lambda m: (m["tier"], m["kickoff_iso"]))
    max_m = int(alert_rules.get("max_matches_in_dashboard", 40))
    matches = matches[:max_m]

    shifts = detect_shifts(matches, prev_state, alert_rules)
    now_utc = datetime.now(timezone.utc)
    now_hkt = now_utc.astimezone(HKT)

    # Cooldown check for lightweight 'check' runs
    last_report_iso = prev_state.get("last_report_at")
    min_mins = int(alert_rules.get("min_minutes_between_reports", 50))
    elapsed_ok = True
    if last_report_iso:
        try:
            elapsed = (now_utc - datetime.fromisoformat(last_report_iso)).total_seconds() / 60.0
            elapsed_ok = elapsed >= min_mins
        except Exception:
            elapsed_ok = True

    should_analyze = args.force or args.mode in ("daily", "hourly") or bool(shifts) or elapsed_ok

    if should_analyze:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        report = run_gemini_analysis(matches, shifts, api_key, model)
        if not report:
            report = build_rule_based_report(matches, shifts)
    else:
        prev_latest = load_json(LATEST_PATH, {})
        report = prev_latest.get("report") or build_rule_based_report(matches, shifts)

    # Summary KPIs
    hil_vals = [m["markets"]["HIL"]["line_value"] for m in matches if m["markets"].get("HIL", {}).get("line_value")]
    fhl_vals = [m["markets"]["FHL"]["line_value"] for m in matches if m["markets"].get("FHL", {}).get("line_value")]
    chl_vals = [m["markets"]["CHL"]["line_value"] for m in matches if m["markets"].get("CHL", {}).get("line_value")]
    fch_vals = [m["markets"]["FCH"]["line_value"] for m in matches if m["markets"].get("FCH", {}).get("line_value")]

    latest_payload = {
        "updated_at_utc": now_utc.isoformat(),
        "updated_at_hkt": now_hkt.strftime("%Y-%m-%d %H:%M HKT"),
        "mode": args.mode,
        "summary": {
            "total_matches": len(matches),
            "tier1_matches": sum(1 for m in matches if m["tier"] == 1),
            "live_matches": sum(1 for m in matches if m["live"]),
            "shifts_count": len(shifts),
            "avg_fhl": round(sum(fhl_vals) / len(fhl_vals), 2) if fhl_vals else None,
            "avg_hil": round(sum(hil_vals) / len(hil_vals), 2) if hil_vals else None,
            "avg_fch": round(sum(fch_vals) / len(fch_vals), 2) if fch_vals else None,
            "avg_chl": round(sum(chl_vals) / len(chl_vals), 2) if chl_vals else None,
        },
        "shifts": shifts[:12],
        "report": report,
        "matches": matches,
    }
    save_json(LATEST_PATH, latest_payload)

    if should_analyze:
        history.append(
            {
                "updated_at_hkt": latest_payload["updated_at_hkt"],
                "mode": args.mode,
                "tempo_outlook": report.get("tempo_outlook"),
                "headline": report.get("headline"),
                "total_matches": len(matches),
                "avg_hil": latest_payload["summary"]["avg_hil"],
                "avg_chl": latest_payload["summary"]["avg_chl"],
                "picks_count": len(report.get("picks", [])),
            }
        )
        save_json(HISTORY_PATH, history[-48:])

    # Save current lines state for next diff
    new_lines_state = {
        m["front_end_id"]: {
            code: {
                "line": mk["line"],
                "line_value": mk["line_value"],
                "high_odds": mk["high_odds"],
                "low_odds": mk["low_odds"],
            }
            for code, mk in m["markets"].items()
        }
        for m in matches
    }
    save_json(
        STATE_PATH,
        {
            "last_checked_at": now_utc.isoformat(),
            "last_report_at": now_utc.isoformat() if should_analyze else last_report_iso,
            "lines": new_lines_state,
        },
    )

    # Discord notification (single webhook URL)
    if should_analyze and not args.dry_run_discord:
        webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        if webhook_url:
            ok = send_discord_webhook(
                webhook_url=webhook_url,
                report=report,
                mode=args.mode,
                shifts=shifts,
                match_count=len(matches),
                dashboard_url=os.getenv("DASHBOARD_URL", "").strip(),
            )
            print(f"[INFO] Discord notification sent: {ok}")
        else:
            print("[INFO] DISCORD_WEBHOOK_URL not configured — skipped Discord push.")

    print(
        f"[DONE] Saved {len(matches)} matches, {len(shifts)} shifts, "
        f"report source={report.get('source')} -> {LATEST_PATH}"
    )


if __name__ == "__main__":
    main()
