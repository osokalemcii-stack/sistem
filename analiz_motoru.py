
import json
import re
from pathlib import Path
from datetime import datetime, timezone, timedelta

SOURCE = Path("bulten.json")
OUTPUT = Path("analiz.json")

MIN_STREAK = 4
PATTERN_LENGTH = 4
SPECIAL_STREAK = 6
MAX_SEQUENCE_DISPLAY = 10
RECENT_FORM_LIMIT = 12
MAX_SCORE_GOALS = 6
SYSTEM_PREDICTION_GROUPS = 3
SYSTEM_PICKS_PER_GROUP = 3

MARKETS = ("İY", "İY EV", "İY DEP", "MS", "MS EV", "MS DEP")

SIGNAL_MARKET_MAP = {
    "A1_EV": "İY", "A1_DEP": "İY",
    "A2_EV": "İY EV", "A2_DEP": "İY DEP",
    "A3_EV": "İY", "A3_DEP": "İY",
    "B1_EV": "MS", "B1_DEP": "MS",
    "B2_EV": "MS EV", "B2_DEP": "MS DEP",
    "C1": "İY", "C2": "MS",
    "C3": "İY EV", "C4": "MS EV",
    "C5": "İY DEP", "C6": "MS DEP",
    "C7": "İY",
}


def parse_score(value):
    if value is None or value == "":
        return None
    m = re.search(r"(\d+)\s*[-:]\s*(\d+)", str(value))
    return (int(m.group(1)), int(m.group(2))) if m else None


def parity(value):
    return "ÇİFT" if value % 2 == 0 else "TEK"


def ordered(history):
    return list(reversed(history or []))


def values_from(history, field, mode="total"):
    out = []
    for item in ordered(history):
        result = parse_score(item.get(field))
        if result is None:
            continue
        if mode == "total":
            out.append(parity(result[0] + result[1]))
        elif mode == "home":
            out.append(parity(result[0]))
        elif mode == "away":
            out.append(parity(result[1]))
    return out


def own_values(history, field):
    out = []
    for item in ordered(history):
        value = item.get(field)
        try:
            if value is not None:
                out.append(parity(int(value)))
        except (ValueError, TypeError):
            pass
    return out


def sequence_text(values):
    return " - ".join(values)


def streak(values):
    if not values:
        return None

    last = values[-1]
    length = 0

    for value in reversed(values):
        if value != last:
            break
        length += 1

    if length < MIN_STREAK:
        return None

    return {
        "length": length,
        "last": last,
        "expected": "ÇİFT" if last == "TEK" else "TEK",
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):]
    }


def periodic_suffix_length(values, period):
    if len(values) < period:
        return 0

    template = values[-period:]
    length = 0

    for offset in range(1, len(values) + 1):
        idx = (period - (offset % period)) % period
        if values[-offset] != template[idx]:
            break
        length += 1

    return length


def alternating(values):
    if len(values) < PATTERN_LENGTH:
        return None

    tail = values[-PATTERN_LENGTH:]

    if not all(tail[i] != tail[i - 1] for i in range(1, len(tail))):
        return None

    length = periodic_suffix_length(values, 2)

    # ÖRÜNTÜ KIRILIR: son gelenin aynısı beklenir.
    # TEK - ÇİFT - TEK - ÇİFT - TEK -> TEK
    expected = tail[-1]

    return {
        "pattern": "DÖNÜŞÜMLÜ",
        "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        "expected": expected
    }


def paired(values):
    if len(values) < PATTERN_LENGTH:
        return None

    tail = values[-4:]

    if not (
        tail[0] == tail[1]
        and tail[2] == tail[3]
        and tail[0] != tail[2]
    ):
        return None

    length = periodic_suffix_length(values, 4)

    # İKİLİ BLOK ÖRÜNTÜSÜ KIRILIR: son gelenin aynısı beklenir.
    return {
        "pattern": "İKİLİ BLOK",
        "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        "expected": tail[-1]
    }


def prediction_for_values(values):
    run = streak(values)

    if run:
        return {
            "expected": run["expected"],
            "kind": "SERİ",
            "length": run["length"],
            "last": run["last"],
            "sequence": run["sequence"],
            "weight": run["length"]
        }

    pattern = alternating(values) or paired(values)

    if pattern:
        return {
            "expected": pattern["expected"],
            "kind": "ÖRÜNTÜ",
            "length": pattern["length"],
            "last": values[-1],
            "sequence": pattern["sequence"],
            "pattern": pattern["pattern"],
            "weight": pattern["length"]
        }

    return None


def add_streak(signals, rule_id, label, values):
    result = streak(values)

    if not result:
        return

    signals.append({
        "ruleId": rule_id,
        "rule": label,
        "kind": "SERİ",
        "length": result["length"],
        "last": result["last"],
        "sequence": result["sequence"],
        "expected": result["expected"],
        "explanation": (
            f"Son {result['length']} maçta aralıksız "
            f"{result['last']} oluştu. Serinin kırılma "
            f"senaryosu {result['expected']}."
        )
    })


def add_pattern(signals, rule_id, label, values, pair=False):
    result = paired(values) if pair else alternating(values)

    if not result:
        return

    signals.append({
        "ruleId": rule_id,
        "rule": label,
        "kind": "ÖRÜNTÜ",
        "length": result["length"],
        "pattern": result["pattern"],
        "sequence": result["sequence"],
        "expected": result["expected"],
        "explanation": (
            f"{result['length']} maçlık {result['pattern'].lower()} "
            f"örüntüsü: {sequence_text(result['sequence'])}. "
            f"Sonraki değer beklentisi {result['expected']}."
        )
    })


def add_analysis(signals, rule_id, label, values):
    add_streak(signals, rule_id, label, values)
    add_pattern(signals, rule_id, label, values)


def special_run(history, kind):
    run = 0

    for item in history or []:
        result = parse_score(item.get("finalScore"))

        if result is None:
            break

        home, away = result
        total = home + away

        if kind == "KG YOK":
            matched = home == 0 or away == 0
        elif kind == "MS 0":
            matched = home == away
        elif kind == "2-3 GOL YOK":
            matched = total not in (2, 3)
        else:
            matched = False

        if not matched:
            break

        run += 1

    return run


def collect_special_series(home_history, away_history):
    result = []

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        for kind in ("KG YOK", "MS 0", "2-3 GOL YOK"):
            length = special_run(history, kind)

            if length >= SPECIAL_STREAK:
                result.append({
                    "side": side,
                    "name": kind,
                    "length": length,
                    "explanation": (
                        f"{side} takımının son {length} maçında "
                        f"{kind} koşulu gerçekleşti."
                    )
                })

    return result


def parse_date(value):
    if not value:
        return None

    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
    except (ValueError, TypeError):
        return None


def is_finished(match):
    code = str(match.get("statusCode") or "").strip().lower()
    status = str(match.get("status") or "").strip().lower()

    finished = {
        "final", "finished", "after_extra_time",
        "after_penalties", "ft", "aet", "pen", "completed"
    }

    return code in finished or status in finished


def is_upcoming(match, now):
    if is_finished(match):
        return False

    dt = parse_date(match.get("date"))

    if dt is None:
        return False

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt >= now


def source_observation(source_name, values, group):
    if not values:
        return {
            "source": source_name,
            "group": group,
            "sampleCount": 0,
            "totalSampleCount": 0,
            "expected": None,
            "weight": 0,
            "summary": "Kullanılabilir geçmiş veri yok."
        }

    recent = values[-RECENT_FORM_LIMIT:]
    odd_count = recent.count("TEK")
    even_count = recent.count("ÇİFT")
    prediction = prediction_for_values(values)

    if prediction:
        expected = prediction["expected"]
        weight = prediction["weight"]
        summary = (
            f"Son {prediction['length']} maçlık "
            f"{prediction['kind'].lower()} çıktısı: {expected}."
        )
    else:
        expected = None
        weight = 0
        summary = (
            f"Son {len(recent)} maçta {odd_count} TEK, "
            f"{even_count} ÇİFT; yeterli seri veya örüntü yok."
        )

    return {
        "source": source_name,
        "group": group,
        "sampleCount": len(recent),
        "totalSampleCount": len(values),
        "oddCount": odd_count,
        "evenCount": even_count,
        "expected": expected,
        "kind": prediction["kind"] if prediction else None,
        "length": prediction["length"] if prediction else 0,
        "weight": weight,
        "sequence": recent[-MAX_SEQUENCE_DISPLAY:],
        "summary": summary
    }


def build_expectations(
    home_history,
    away_history,
    ref_history,
    home_name=None,
    away_name=None
):
    # İY ve MS toplam pazarları toplam gol serilerinden beslenir.
    # Takım pazarları sadece ilgili takımın kendi attığı gollerden beslenir.
    market_sources = {
        "İY": [
            (
                "EV takımının maçları - toplam İY gol",
                "EV TAKIMI",
                values_from(home_history, "halfTimeScore", "total")
            ),
            (
                "DEP takımının maçları - toplam İY gol",
                "DEP TAKIMI",
                values_from(away_history, "halfTimeScore", "total")
            ),
            (
                "Hakem maçları - toplam İY gol",
                "HAKEM",
                values_from(ref_history, "halfTimeScore", "total")
            )
        ],
        "İY EV": [
            (
                "EV takımının kendi attığı İY golleri",
                "DOĞRUDAN",
                own_values(home_history, "teamGoalsHT")
            )
        ],
        "İY DEP": [
            (
                "DEP takımının kendi attığı İY golleri",
                "DOĞRUDAN",
                own_values(away_history, "teamGoalsHT")
            )
        ],
        "MS": [
            (
                "EV takımının maçları - toplam MS gol",
                "EV TAKIMI",
                values_from(home_history, "finalScore", "total")
            ),
            (
                "DEP takımının maçları - toplam MS gol",
                "DEP TAKIMI",
                values_from(away_history, "finalScore", "total")
            ),
            (
                "Hakem maçları - toplam MS gol",
                "HAKEM",
                values_from(ref_history, "finalScore", "total")
            )
        ],
        "MS EV": [
            (
                "EV takımının kendi attığı MS golleri",
                "DOĞRUDAN",
                own_values(home_history, "teamGoalsFT")
            )
        ],
        "MS DEP": [
            (
                "DEP takımının kendi attığı MS golleri",
                "DOĞRUDAN",
                own_values(away_history, "teamGoalsFT")
            )
        ]
    }

    expectations = {}
    details = {}

    for market in MARKETS:
        sources = market_sources[market]

        source_details = [
            source_observation(name, values, group)
            for name, group, values in sources
        ]

        # Takım golü pazarları tek ve bağımsız kaynaktan karar alır.
        if market in ("İY EV", "İY DEP", "MS EV", "MS DEP"):
            only = source_details[0]
            decision = only["expected"] or "DEĞİŞKEN"

            votes = {
                "TEK": only["weight"] if decision == "TEK" else 0,
                "ÇİFT": only["weight"] if decision == "ÇİFT" else 0
            }

            group_votes = {"DOĞRUDAN": votes.copy()}

        else:
            group_votes = {
                group: {"TEK": 0, "ÇİFT": 0}
                for group in ("EV TAKIMI", "DEP TAKIMI", "HAKEM")
            }

            for obs in source_details:
                if obs["expected"] in ("TEK", "ÇİFT"):
                    group = obs["group"]
                    group_votes[group][obs["expected"]] = max(
                        group_votes[group][obs["expected"]],
                        obs["weight"]
                    )

            votes = {
                p: sum(group_votes[g][p] for g in group_votes)
                for p in ("TEK", "ÇİFT")
            }

            decision = (
                "TEK" if votes["TEK"] > votes["ÇİFT"]
                else "ÇİFT" if votes["ÇİFT"] > votes["TEK"]
                else "DEĞİŞKEN"
            )

        expectations[market] = decision

        details[market] = {
            "decision": decision,
            "votes": votes,
            "groupVotes": group_votes,
            "sources": source_details,
            "supportCount": (
                sum(1 for x in source_details if x["expected"] == decision)
                if decision != "DEĞİŞKEN" else 0
            ),
            "conflict": votes["TEK"] > 0 and votes["ÇİFT"] > 0
        }

    return expectations, details


def score_market_parities(ht_home, ht_away, ft_home, ft_away):
    return {
        "İY": parity(ht_home + ht_away),
        "İY EV": parity(ht_home),
        "İY DEP": parity(ht_away),
        "MS": parity(ft_home + ft_away),
        "MS EV": parity(ft_home),
        "MS DEP": parity(ft_away)
    }


def build_score_candidates(expectations, details):
    # Skor adayları pazar kararlarını değiştiremez.
    ranked = []

    for hth in range(MAX_SCORE_GOALS + 1):
        for hta in range(MAX_SCORE_GOALS + 1):
            for fth in range(hth, MAX_SCORE_GOALS + 1):
                for fta in range(hta, MAX_SCORE_GOALS + 1):

                    parities = score_market_parities(
                        hth, hta, fth, fta
                    )

                    checked = [
                        market for market in MARKETS
                        if expectations.get(market) in ("TEK", "ÇİFT")
                    ]

                    matched = [
                        market for market in checked
                        if parities[market] == expectations[market]
                    ]

                    support = sum(
                        int(
                            (details.get(market, {}).get("votes") or {})
                            .get(parities[market], 0)
                        )
                        for market in MARKETS
                    )

                    ranked.append({
                        "halfTimeScore": f"{hth}-{hta}",
                        "finalScore": f"{fth}-{fta}",
                        "parities": parities,
                        "ruleSupport": support,
                        "matchedMarkets": len(matched),
                        "checkedMarkets": len(checked),
                        "matchingMarketNames": matched
                    })

    ranked.sort(
        key=lambda x: (
            x["matchedMarkets"],
            x["ruleSupport"]
        ),
        reverse=True
    )

    scenarios = []

    if ranked:
        best_key = (
            ranked[0]["matchedMarkets"],
            ranked[0]["ruleSupport"]
        )

        for item in ranked:
            current_key = (
                item["matchedMarkets"],
                item["ruleSupport"]
            )

            if current_key != best_key:
                break

            scenarios.append({
                "halfTimeScore": item["halfTimeScore"],
                "finalScore": item["finalScore"],
                "parities": item["parities"],
                "ruleSupport": item["ruleSupport"],
                "matchedMarkets": item["matchedMarkets"],
                "checkedMarkets": item["checkedMarkets"],
                "matchingMarketNames": item["matchingMarketNames"]
            })

            if len(scenarios) >= 6:
                break

    return expectations, scenarios, {
        "available": bool(scenarios),
        "compatibleCount": len(scenarios),
        "fixedMarketCount": sum(
            1 for m in MARKETS
            if expectations.get(m) in ("TEK", "ÇİFT")
        ),
        "selectedParities": expectations,
        "reason": (
            "Skor adayları bağımsız pazar beklentileriyle karşılaştırılır. "
            "Pazar beklentileri skor adaylarından türetilmez. "
            "Tüm beklentiler aynı anda sağlanamıyorsa en fazla pazarı "
            "eşleştiren adaylar gösterilir."
        )
    }


def attach_signal_consistency(signals, expectations):
    summary = {
        "compatible": 0,
        "conflicting": 0,
        "uncertain": 0
    }

    for signal in signals:
        market = SIGNAL_MARKET_MAP.get(signal.get("ruleId"))
        decision = expectations.get(market) if market else None
        expected = signal.get("expected")

        signal["market"] = market
        signal["marketDecision"] = decision or "DEĞİŞKEN"

        if expected not in ("TEK", "ÇİFT") or decision not in ("TEK", "ÇİFT"):
            signal["consistency"] = "BELIRSIZ"
            signal["consistencyText"] = (
                "Karşılaştırma için yeterli pazar beklentisi yok."
            )
            summary["uncertain"] += 1

        elif expected == decision:
            signal["consistency"] = "UYUMLU"
            signal["consistencyText"] = (
                f"Sinyal ve {market} pazarı aynı sonucu gösteriyor: {decision}."
            )
            summary["compatible"] += 1

        else:
            signal["consistency"] = "CELISEN"
            signal["consistencyText"] = (
                f"Sinyal {expected} diyor; {market} pazarının "
                f"bağımsız beklentisi {decision}."
            )
            summary["conflicting"] += 1

    return summary


def analyze_match(match):
    home_history = match.get("homeMatches") or []
    away_history = match.get("awayMatches") or []
    ref_history = match.get("refMatches") or []

    signals = []

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        add_pattern(
            signals,
            f"A1_{side}",
            f"İY TOPLAM ÖRÜNTÜ ({side})",
            values_from(history, "halfTimeScore", "total")
        )

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        add_analysis(
            signals,
            f"A2_{side}",
            f"İY TAKIM GOLÜ ({side})",
            own_values(history, "teamGoalsHT")
        )

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        add_streak(
            signals,
            f"A3_{side}",
            f"İY TOPLAM SERİ ({side})",
            values_from(history, "halfTimeScore", "total")
        )

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        add_pattern(
            signals,
            f"B1_{side}",
            f"MS TOPLAM ÖRÜNTÜ ({side})",
            values_from(history, "finalScore", "total")
        )

    for side, history in (
        ("EV", home_history),
        ("DEP", away_history)
    ):
        add_analysis(
            signals,
            f"B2_{side}",
            f"MS TAKIM GOLÜ ({side})",
            own_values(history, "teamGoalsFT")
        )

    ref_ht = values_from(ref_history, "halfTimeScore", "total")
    ref_ft = values_from(ref_history, "finalScore", "total")

    add_analysis(signals, "C1", "HAKEM İY TOPLAM", ref_ht)
    add_analysis(signals, "C2", "HAKEM MS TOPLAM", ref_ft)

    add_analysis(
        signals, "C3", "HAKEM EV SAHİBİ İY GOL",
        values_from(ref_history, "halfTimeScore", "home")
    )
    add_analysis(
        signals, "C4", "HAKEM EV SAHİBİ MS GOL",
        values_from(ref_history, "finalScore", "home")
    )
    add_analysis(
        signals, "C5", "HAKEM DEPLASMAN İY GOL",
        values_from(ref_history, "halfTimeScore", "away")
    )
    add_analysis(
        signals, "C6", "HAKEM DEPLASMAN MS GOL",
        values_from(ref_history, "finalScore", "away")
    )

    add_pattern(
        signals, "C7", "HAKEM İY İKİLİ BLOK",
        ref_ht, pair=True
    )

    expectations, details = build_expectations(
        home_history,
        away_history,
        ref_history,
        match.get("home"),
        match.get("away")
    )

    consistency = attach_signal_consistency(signals, expectations)

    fixed_expectations, scenarios, scenario_meta = build_score_candidates(
        expectations,
        details
    )

    return {
        "signals": signals,
        "expectations": fixed_expectations,
        "rawExpectations": expectations,
        "expectationDetails": details,
        "scoreScenarios": scenarios,
        "scenarioAnalysis": scenario_meta,
        "consistencySummary": consistency,
        "specialSeries": collect_special_series(
            home_history, away_history
        ),
        "dataQuality": {
            "homeHistory": len(home_history),
            "awayHistory": len(away_history),
            "refereeHistory": len(ref_history)
        }
    }


def build_system_predictions(matches, target_date):
    candidates = []
    tz_tr = timezone(timedelta(hours=3))

    for match in matches:
        dt = parse_date(match.get("date"))

        if dt is None:
            continue

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        if dt.astimezone(tz_tr).date() != target_date:
            continue

        scenarios = match.get("scoreScenarios") or []

        if not scenarios:
            continue

        signals = match.get("signals") or []
        best = scenarios[0]

        candidates.append({
            "id": match.get("id"),
            "date": match.get("date"),
            "country": match.get("country"),
            "league": match.get("league"),
            "home": match.get("home"),
            "away": match.get("away"),
            "signalCount": len(signals),
            "maxSeriesLength": max(
                [
                    s.get("length", 0)
                    for s in signals
                    if s.get("kind") == "SERİ"
                ] + [0]
            ),
            "maxPatternLength": max(
                [
                    s.get("length", 0)
                    for s in signals
                    if s.get("kind") == "ÖRÜNTÜ"
                ] + [0]
            ),
            "ruleScore": best.get("ruleSupport", 0),
            "featuredScore": best.get("finalScore"),
            "featuredHalfTimeScore": best.get("halfTimeScore"),
            "matchedMarkets": best.get("matchedMarkets", 0),
            "checkedMarkets": best.get("checkedMarkets", 0)
        })

    candidates.sort(
        key=lambda x: (
            x["matchedMarkets"],
            x["ruleScore"],
            x["signalCount"],
            x["maxSeriesLength"],
            x["maxPatternLength"]
        ),
        reverse=True
    )

    selected = candidates[
        :SYSTEM_PREDICTION_GROUPS * SYSTEM_PICKS_PER_GROUP
    ]

    groups = []

    for i in range(SYSTEM_PREDICTION_GROUPS):
        picks = selected[
            i * SYSTEM_PICKS_PER_GROUP:
            (i + 1) * SYSTEM_PICKS_PER_GROUP
        ]

        if picks:
            groups.append({
                "group": i + 1,
                "title": f"Grup {i + 1}",
                "matches": picks
            })

    return {
        "date": target_date.isoformat(),
        "targetCount": 9,
        "selectedCount": len(selected),
        "groupCount": len(groups),
        "groups": groups,
        "note": (
            "Sıralama seri/örüntü desteği ve pazar uyum sayısına dayanır; "
            "garanti değildir."
        )
    }


def main():
    if not SOURCE.exists():
        raise SystemExit("HATA: bulten.json bulunamadı.")

    try:
        with SOURCE.open("r", encoding="utf-8") as f:
            matches = json.load(f)
    except json.JSONDecodeError as e:
        raise SystemExit(
            f"HATA: bulten.json JSON biçimi geçersiz: {e}"
        )

    if not isinstance(matches, list):
        raise SystemExit(
            "HATA: bulten.json liste biçiminde değil."
        )

    now = datetime.now(timezone.utc)

    results = []
    finished_count = 0
    upcoming_count = 0

    for match in matches:
        if not isinstance(match, dict):
            continue

        if is_finished(match):
            finished_count += 1
            continue

        if not is_upcoming(match, now):
            continue

        upcoming_count += 1

        analysis = analyze_match(match)
        signals = analysis["signals"]
        special = analysis["specialSeries"]

        if not signals and not special:
            continue

        series = [
            s for s in signals
            if s.get("kind") == "SERİ"
        ]

        patterns = [
            s for s in signals
            if s.get("kind") == "ÖRÜNTÜ"
        ]

        scenarios = analysis["scoreScenarios"]

        results.append({
            "id": match.get("id"),
            "date": match.get("date"),
            "country": match.get("country"),
            "league": match.get("league"),
            "home": match.get("home"),
            "away": match.get("away"),
            "referee": match.get("referee"),
            **analysis,
            "signalCount": len(signals),
            "seriesCount": len(series),
            "patternCount": len(patterns),
            "maxSeriesLength": max(
                [s.get("length", 0) for s in series] + [0]
            ),
            "maxPatternLength": max(
                [s.get("length", 0) for s in patterns] + [0]
            ),
            "summary": (
                f"{len(signals)} sinyal: {len(series)} seri, "
                f"{len(patterns)} örüntü. En güçlü skor adayı: "
                f"{scenarios[0]['finalScore'] if scenarios else 'yok'}."
            )
        })

    results.sort(
        key=lambda x: (
            x["signalCount"],
            x["maxSeriesLength"],
            x["maxPatternLength"]
        ),
        reverse=True
    )

    tz_tr = timezone(timedelta(hours=3))
    target_date = now.astimezone(tz_tr).date()

    predictions = build_system_predictions(
        results,
        target_date
    )

    output = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "SportStatsAPI",
        "method": {
            "minimumStreak": MIN_STREAK,
            "patternLength": PATTERN_LENGTH,
            "minimumSpecialStreak": SPECIAL_STREAK,
            "ruleFamilyCount": 12,
            "scoreScenarioMethod": (
                "Altı pazar bağımsız hesaplanır. Skor adayları bu "
                "kararlarla karşılaştırılır; skor adayları pazar "
                "kararlarını değiştiremez."
            ),
            "scoreScenarioGoalLimit": MAX_SCORE_GOALS,
            "marketDefinitions": {
                "İY": "İlk yarı toplam gol serisi",
                "İY EV": "Ev sahibinin ilk yarıda kendi attığı gol serisi",
                "İY DEP": "Deplasmanın ilk yarıda kendi attığı gol serisi",
                "MS": "Maç sonu toplam gol serisi",
                "MS EV": "Ev sahibinin maç sonunda kendi attığı gol serisi",
                "MS DEP": "Deplasmanın maç sonunda kendi attığı gol serisi"
            },
            "excludedFactors": [
                "favori/deplasman üstünlüğü",
                "takım gücü",
                "puan durumu",
                "oranlar",
                "gol ortalaması",
                "Poisson",
                "beklenen gol"
            ],
            "note": (
                "Seri kırılma beklentisi istatistiksel garanti değildir. "
                "Veri yetersizse pazar DEĞİŞKEN bırakılır."
            )
        },
        "summary": {
            "sourceMatches": len(matches),
            "finishedMatches": finished_count,
            "upcomingMatches": upcoming_count,
            "matchesWithSignals": len(results),
            "totalSignals": sum(
                x["signalCount"] for x in results
            ),
            "systemPredictionCount": predictions["selectedCount"]
        },
        "systemPredictions": predictions,
        "matches": results
    }

    temp = OUTPUT.with_suffix(".tmp")

    with temp.open("w", encoding="utf-8") as f:
        json.dump(
            output,
            f,
            ensure_ascii=False,
            indent=2
        )

    temp.replace(OUTPUT)

    print("ANALİZ TAMAMLANDI")
    print(
        f"Kaynak maç: {len(matches)} | "
        f"Gelecek: {upcoming_count}"
    )
    print(
        f"Analiz kaydı: {len(results)} | "
        f"Öne çıkan: {predictions['selectedCount']}/9"
    )
    print("analiz.json kaydedildi.")


if __name__ == "__main__":
    main()
