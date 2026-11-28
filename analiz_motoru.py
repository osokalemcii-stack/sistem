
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


def parse_score(value):
    if value is None or value == "":
        return None

    m = re.search(r"(\d+)\s*[-:]\s*(\d+)", str(value))

    return (
        (int(m.group(1)), int(m.group(2)))
        if m else None
    )


def parity(value):
    return "ÇİFT" if value % 2 == 0 else "TEK"


def ordered(history):
    # Kaynak dosya geçmiş maçları en yeniden eskiye sıralar.
    return list(reversed(history or []))


def values_from(history, field, mode="total"):
    out = []

    for item in ordered(history):
        result = parse_score(item.get(field))

        if result is None:
            continue

        if mode == "total":
            out.append(parity(sum(result)))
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


def venue_values(history, team_name, venue, field):
    out = []

    for item in ordered(history):
        if venue == "home" and item.get("home") != team_name:
            continue

        if venue == "away" and item.get("away") != team_name:
            continue

        try:
            value = item.get(field)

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

    if not all(
        tail[i] != tail[i - 1]
        for i in range(1, len(tail))
    ):
        return None

    length = periodic_suffix_length(values, 2)

    return {
        "pattern": "DÖNÜŞÜMLÜ",
        "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        "expected": tail[-1]
    }


def paired(values):
    if len(values) < PATTERN_LENGTH:
        return None

    tail = values[-PATTERN_LENGTH:]

    if not (
        tail[0] == tail[1]
        and tail[2] == tail[3]
        and tail[0] != tail[2]
    ):
        return None

    length = periodic_suffix_length(values, 4)

    return {
        "pattern": "İKİLİ BLOK",
        "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        "expected": tail[-1]
    }


def add_streak(signals, rule_id, label, values):
    result = streak(values)

    if result:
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
                f"{result['last']} oluştu. "
                f"Serinin kırılma senaryosu {result['expected']}."
            )
        })


def add_pattern(signals, rule_id, label, values, pair=False):
    result = paired(values) if pair else alternating(values)

    if result:
        signals.append({
            "ruleId": rule_id,
            "rule": label,
            "kind": "ÖRÜNTÜ",
            "length": result["length"],
            "pattern": result["pattern"],
            "sequence": result["sequence"],
            "expected": result["expected"],
            "explanation": (
                f"{result['length']} maçtır devam eden "
                f"{result['pattern'].lower()} örüntüsü: "
                f"{sequence_text(result['sequence'])}. "
                f"Mevcut kuralın sonraki değer beklentisi "
                f"{result['expected']}."
            )
        })


def add_analysis(signals, rule_id, label, values):
    add_streak(signals, rule_id, label, values)
    add_pattern(signals, rule_id, label, values)


def special_run(history, kind):
    run = 0

    for item in (history or []):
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
    code = str(
        match.get("statusCode") or ""
    ).strip().lower()

    status = str(
        match.get("status") or ""
    ).strip().lower()

    finished = {
        "final",
        "finished",
        "after_extra_time",
        "after_penalties",
        "ft",
        "aet",
        "pen",
        "completed"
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


def source_observation(source_name, values, group):
    if not values:
        return {
            "source": source_name,
            "group": group,
            "sampleCount": 0,
            "totalSampleCount": 0,
            "expected": None,
            "weight": 0,
            "summary": "Bu kaynak için kullanılabilir geçmiş veri yok."
        }

    recent = values[-RECENT_FORM_LIMIT:]

    odd_count = recent.count("TEK")
    even_count = recent.count("ÇİFT")

    prediction = prediction_for_values(values)

    if prediction:
        expected = prediction["expected"]
        length = prediction["length"]

        if prediction["kind"] == "SERİ":
            summary = (
                f"Son {length} maçta {prediction['last']} "
                f"aralıksız oluştu. Serinin kırılma senaryosu "
                f"{expected}."
            )
        else:
            summary = (
                f"{length} maçtır süren "
                f"{prediction['pattern'].lower()} örüntüsü. "
                f"Kural çıktısı {expected}."
            )

        weight = prediction["weight"]

    else:
        expected = None
        weight = 0
        length = 0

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
        "length": length,
        "weight": weight,
        "sequence": recent[-MAX_SEQUENCE_DISPLAY:],
        "summary": summary
    }


def build_expectations(
    home_history,
    away_history,
    ref_history,
    home_name,
    away_name
):
    markets = {
        "İY": [
            (
                "EV TAKIMIN MAÇLARINDA TOPLAM İY GOL",
                "EV TAKIMI",
                values_from(home_history, "halfTimeScore", "total")
            ),
            (
                "DEP TAKIMIN MAÇLARINDA TOPLAM İY GOL",
                "DEP TAKIMI",
                values_from(away_history, "halfTimeScore", "total")
            ),
            (
                "HAKEMİN MAÇLARINDA TOPLAM İY GOL",
                "HAKEM",
                values_from(ref_history, "halfTimeScore", "total")
            )
        ],

        "İY EV": [
            (
                "EV TAKIMIN MAÇLARINDA EV SAHİBİ İY GOLLERİ",
                "EV TAKIMI",
                values_from(home_history, "halfTimeScore", "home")
            ),
            (
                "EV TAKIMIN KENDİ SAHASINDA ATTIĞI İY GOLLER",
                "EV TAKIMI",
                venue_values(
                    home_history, home_name, "home", "teamGoalsHT"
                )
            ),
            (
                "DEP TAKIMIN MAÇLARINDA EV SAHİBİ İY GOLLERİ",
                "DEP TAKIMI",
                values_from(away_history, "halfTimeScore", "home")
            ),
            (
                "DEP TAKIMIN DEPLASMANDA YEDİĞİ İY GOLLER",
                "DEP TAKIMI",
                venue_values(
                    away_history, away_name, "away", "opponentGoalsHT"
                )
            ),
            (
                "HAKEMİN MAÇLARINDA EV SAHİBİ İY GOLLERİ",
                "HAKEM",
                values_from(ref_history, "halfTimeScore", "home")
            )
        ],

        "İY DEP": [
            (
                "EV TAKIMIN MAÇLARINDA DEPLASMAN İY GOLLERİ",
                "EV TAKIMI",
                values_from(home_history, "halfTimeScore", "away")
            ),
            (
                "EV TAKIMIN KENDİ SAHASINDA YEDİĞİ İY GOLLER",
                "EV TAKIMI",
                venue_values(
                    home_history, home_name, "home", "opponentGoalsHT"
                )
            ),
            (
                "DEP TAKIMIN MAÇLARINDA DEPLASMAN İY GOLLERİ",
                "DEP TAKIMI",
                values_from(away_history, "halfTimeScore", "away")
            ),
            (
                "DEP TAKIMIN DEPLASMANDA ATTIĞI İY GOLLER",
                "DEP TAKIMI",
                venue_values(
                    away_history, away_name, "away", "teamGoalsHT"
                )
            ),
            (
                "HAKEMİN MAÇLARINDA DEPLASMAN İY GOLLERİ",
                "HAKEM",
                values_from(ref_history, "halfTimeScore", "away")
            )
        ],

        "MS": [
            (
                "EV TAKIMIN MAÇLARINDA TOPLAM MS GOL",
                "EV TAKIMI",
                values_from(home_history, "finalScore", "total")
            ),
            (
                "DEP TAKIMIN MAÇLARINDA TOPLAM MS GOL",
                "DEP TAKIMI",
                values_from(away_history, "finalScore", "total")
            ),
            (
                "HAKEMİN MAÇLARINDA TOPLAM MS GOL",
                "HAKEM",
                values_from(ref_history, "finalScore", "total")
            )
        ],

        "MS EV": [
            (
                "EV TAKIMIN MAÇLARINDA EV SAHİBİ MS GOLLERİ",
                "EV TAKIMI",
                values_from(home_history, "finalScore", "home")
            ),
            (
                "EV TAKIMIN KENDİ SAHASINDA ATTIĞI MS GOLLER",
                "EV TAKIMI",
                venue_values(
                    home_history, home_name, "home", "teamGoalsFT"
                )
            ),
            (
                "DEP TAKIMIN MAÇLARINDA EV SAHİBİ MS GOLLERİ",
                "DEP TAKIMI",
                values_from(away_history, "finalScore", "home")
            ),
            (
                "DEP TAKIMIN DEPLASMANDA YEDİĞİ MS GOLLER",
                "DEP TAKIMI",
                venue_values(
                    away_history, away_name, "away", "opponentGoalsFT"
                )
            ),
            (
                "HAKEMİN MAÇLARINDA EV SAHİBİ MS GOLLERİ",
                "HAKEM",
                values_from(ref_history, "finalScore", "home")
            )
        ],

        "MS DEP": [
            (
                "EV TAKIMIN MAÇLARINDA DEPLASMAN MS GOLLERİ",
                "EV TAKIMI",
                values_from(home_history, "finalScore", "away")
            ),
            (
                "EV TAKIMIN KENDİ SAHASINDA YEDİĞİ MS GOLLER",
                "EV TAKIMI",
                venue_values(
                    home_history, home_name, "home", "opponentGoalsFT"
                )
            ),
            (
                "DEP TAKIMIN MAÇLARINDA DEPLASMAN MS GOLLERİ",
                "DEP TAKIMI",
                values_from(away_history, "finalScore", "away")
            ),
            (
                "DEP TAKIMIN DEPLASMANDA ATTIĞI MS GOLLER",
                "DEP TAKIMI",
                venue_values(
                    away_history, away_name, "away", "teamGoalsFT"
                )
            ),
            (
                "HAKEMİN MAÇLARINDA DEPLASMAN GOLLERİ",
                "HAKEM",
                values_from(ref_history, "finalScore", "away")
            )
        ]
    }

    expectations = {}
    details = {}

    for market, sources in markets.items():
        group_votes = {
            g: {"TEK": 0, "ÇİFT": 0}
            for g in ("EV TAKIMI", "DEP TAKIMI", "HAKEM")
        }

        source_details = []

        for source_name, group, vals in sources:
            obs = source_observation(source_name, vals, group)
            source_details.append(obs)

            if obs["expected"]:
                group_votes[group][obs["expected"]] = max(
                    group_votes[group][obs["expected"]],
                    obs["weight"]
                )

        votes = {
            parity_name: sum(
                gv[parity_name] for gv in group_votes.values()
            )
            for parity_name in ("TEK", "ÇİFT")
        }

        decision = (
            "TEK" if votes["TEK"] > votes["ÇİFT"]
            else "ÇİFT" if votes["ÇİFT"] > votes["TEK"]
            else "DEĞİŞKEN"
        )

        support_count = sum(
            1
            for gv in group_votes.values()
            if (
                decision in ("TEK", "ÇİFT")
                and gv[decision] >
                gv["ÇİFT" if decision == "TEK" else "TEK"]
                and gv[decision] > 0
            )
        )

        expectations[market] = decision

        details[market] = {
            "decision": decision,
            "votes": votes,
            "groupVotes": group_votes,
            "sources": source_details,
            "supportCount": support_count,
            "conflict": (
                votes["TEK"] > 0 and votes["ÇİFT"] > 0
            )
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


def build_score_candidates(details):
    """
    KÖKTEN TUTARLILIK KONTROLÜ:

    1. Altı pazarın tamamı matematiksel olarak tutarlı skorlarla taranır.
    2. En yüksek kural desteğine sahip skor bulunur.
    3. Bu skorun altı pazar kararı referans alınır.
    4. Yalnızca altı pazarın tamamında aynı TEK/ÇİFT kararını
       üreten skorlar yayımlanır.
    5. Farklı pazar kararı üreten skorlar aday listesinden çıkarılır.

    Skorlar olasılık değildir. Sıralama yalnızca seri/örüntü
    kural oylarının desteğine dayanır.
    """

    ranked = []

    for hth in range(MAX_SCORE_GOALS + 1):
        for hta in range(MAX_SCORE_GOALS + 1):
            for fth in range(hth, MAX_SCORE_GOALS + 1):
                for fta in range(hta, MAX_SCORE_GOALS + 1):

                    parities = score_market_parities(
                        hth, hta, fth, fta
                    )

                    total_vote = 0
                    supported = 0
                    group_support = 0

                    for market in MARKETS:
                        detail = details.get(market) or {}
                        votes = detail.get("votes") or {}

                        chosen = parities[market]
                        weight = int(votes.get(chosen) or 0)

                        total_vote += weight
                        supported += int(weight > 0)

                        groups = detail.get("groupVotes") or {}
                        opposite = (
                            "ÇİFT" if chosen == "TEK" else "TEK"
                        )

                        group_support += sum(
                            1
                            for group in groups.values()
                            if (
                                int(group.get(chosen) or 0)
                                > int(group.get(opposite) or 0)
                                and int(group.get(chosen) or 0) > 0
                            )
                        )

                    ranked.append({
                        "halfTimeScore": f"{hth}-{hta}",
                        "finalScore": f"{fth}-{fta}",
                        "parities": parities,
                        "ruleSupport": total_vote,
                        "supportedMarkets": supported,
                        "groupSupport": group_support
                    })

    if not ranked:
        return {}, [], {
            "available": False,
            "reason": "Skor adayı üretilemedi."
        }

    # En yüksek destekli skor belirlenir.
    ranked.sort(
        key=lambda x: (
            x["ruleSupport"],
            x["supportedMarkets"],
            x["groupSupport"]
        ),
        reverse=True
    )

    best = ranked[0]

    # Bu skorun altı pazar kararı referans karardır.
    selected_parities = best["parities"]

    best_key = (
        best["ruleSupport"],
        best["supportedMarkets"],
        best["groupSupport"]
    )

    # Yalnızca aynı puana ve aynı altı pazar kararına sahip
    # skorları seç.
    compatible = []

    for candidate in ranked:
        candidate_key = (
            candidate["ruleSupport"],
            candidate["supportedMarkets"],
            candidate["groupSupport"]
        )

        if candidate_key != best_key:
            continue

        all_markets_match = all(
            candidate["parities"].get(market)
            == selected_parities.get(market)
            for market in MARKETS
        )

        if all_markets_match:
            compatible.append(candidate)

    scenarios = []

    for candidate in compatible[:6]:
        scenarios.append({
            "halfTimeScore": candidate["halfTimeScore"],
            "finalScore": candidate["finalScore"],
            "parities": candidate["parities"],
            "ruleSupport": candidate["ruleSupport"],
            "matchedMarkets": candidate["supportedMarkets"],
            "checkedMarkets": list(MARKETS)
        })

    # Son güvenlik kontrolü: yayımlanan hiçbir aday,
    # seçilen pazar kararlarından farklı olamaz.
    for scenario in scenarios:
        for market in MARKETS:
            if scenario["parities"][market] != selected_parities[market]:
                raise ValueError(
                    f"Skor tutarlılık hatası: {market}"
                )

    return selected_parities, scenarios, {
        "available": True,
        "compatibleCount": len(compatible),
        "topTieCount": len(scenarios),
        "fixedMarketCount": 6,
        "maximumGoalsPerTeam": MAX_SCORE_GOALS,
        "ruleScore": best["ruleSupport"],
        "supportedMarkets": best["supportedMarkets"],
        "selectedParities": selected_parities,
        "reason": (
            "Yayımlanan bütün skor adayları aynı altı pazar "
            "kararını destekler. Farklı TEK/ÇİFT kombinasyonu "
            "üreten skorlar aday listesinden çıkarılmıştır. "
            "Sıralama seri/örüntü kural oylarına dayanır; "
            "olasılık veya garanti değildir."
        )
    }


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

    ref_ht = values_from(
        ref_history, "halfTimeScore", "total"
    )

    ref_ft = values_from(
        ref_history, "finalScore", "total"
    )

    add_analysis(
        signals, "C1", "HAKEM İY TOPLAM", ref_ht
    )

    add_analysis(
        signals, "C2", "HAKEM MS TOPLAM", ref_ft
    )

    add_analysis(
        signals,
        "C3",
        "HAKEM EV SAHİBİ İY GOL",
        values_from(ref_history, "halfTimeScore", "home")
    )

    add_analysis(
        signals,
        "C4",
        "HAKEM EV SAHİBİ MS GOL",
        values_from(ref_history, "finalScore", "home")
    )

    add_analysis(
        signals,
        "C5",
        "HAKEM DEPLASMAN İY GOL",
        values_from(ref_history, "halfTimeScore", "away")
    )

    add_analysis(
        signals,
        "C6",
        "HAKEM DEPLASMAN MS GOL",
        values_from(ref_history, "finalScore", "away")
    )

    add_pattern(
        signals,
        "C7",
        "HAKEM İY İKİLİ BLOK",
        ref_ht,
        pair=True
    )

    raw_expectations, details = build_expectations(
        home_history,
        away_history,
        ref_history,
        match.get("home"),
        match.get("away")
    )

    # Skor motoru artık altı pazarın tek ve tutarlı kararını üretir.
    coherent_expectations, scenarios, scenario_meta = (
        build_score_candidates(details)
    )

    special = collect_special_series(
        home_history,
        away_history
    )

    return {
        "signals": signals,
        "expectations": coherent_expectations,
        "rawExpectations": raw_expectations,
        "expectationDetails": details,
        "scoreScenarios": scenarios,
        "scenarioAnalysis": scenario_meta,
        "specialSeries": special,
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
            "featuredHalfTimeScore": best.get("halfTimeScore")
        })

    candidates.sort(
        key=lambda x: (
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
            "Öne çıkan sıralaması yalnızca seri/örüntü "
            "kuralları ve bunların altı pazara verdiği "
            "oy desteğine dayanır."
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
                [
                    s.get("length", 0)
                    for s in series
                ] + [0]
            ),

            "maxPatternLength": max(
                [
                    s.get("length", 0)
                    for s in patterns
                ] + [0]
            ),

            "summary": (
                f"{len(signals)} seri/örüntü sinyali: "
                f"{len(series)} seri, {len(patterns)} örüntü. "
                f"En güçlü skor adayı: "
                f"{analysis['scoreScenarios'][0]['finalScore'] if analysis['scoreScenarios'] else 'yok'}."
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
                "Altı pazarın seri/örüntü oylarıyla "
                "matematiksel olarak tutarlı skor adaylarının "
                "sıralanması; yayımlanan adayların tamamı "
                "aynı altı pazar kararını taşır."
            ),

            "scoreScenarioGoalLimit": MAX_SCORE_GOALS,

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
                "6+ özel seriler yalnızca ayrı bilgi olarak "
                "gösterilir; skor sıralamasına katılmaz. "
                "Seri kırılma beklentileri ana pazar kararı "
                "ile aynı şey değildir."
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
