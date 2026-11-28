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

# ============================================================
# TEMEL VERI ISLEMLERI
# ============================================================

def score(value):
    if value is None or value == "":
        return None
    found = re.search(r"(\d+)\s*[-:]\s*(\d+)", str(value))
    if not found:
        return None
    return int(found.group(1)), int(found.group(2))


def parity(value):
    if value is None:
        return None
    return "ÇİFT" if value % 2 == 0 else "TEK"


def ordered(history):
    # bulten_cek.py geçmiş maçları en yeniden eskiye sıralayarak ekliyor.
    return list(reversed(history or []))


def total_values(history, field):
    values = []
    for item in ordered(history):
        result = score(item.get(field))
        if result is not None:
            values.append(parity(sum(result)))
    return values


def own_values(history, field):
    values = []
    for item in ordered(history):
        value = item.get(field)
        if value is not None:
            try:
                values.append(parity(int(value)))
            except (ValueError, TypeError):
                pass
    return values


def side_values(history, field, side):
    values = []
    for item in ordered(history):
        result = score(item.get(field))
        if result is not None:
            values.append(parity(result[0] if side == "home" else result[1]))
    return values


def sequence_text(values):
    return " - ".join(str(value) for value in values)


# ============================================================
# SERI VE ORUNTU MEKANIZMALARI
# ============================================================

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
        "type": "SERİ", "length": length, "last": last,
        "expected": "ÇİFT" if last == "TEK" else "TEK",
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):]
    }


def periodic_suffix_length(values, period):
    if len(values) < period:
        return 0
    template = values[-period:]
    length = 0
    for offset in range(1, len(values) + 1):
        template_index = (period - (offset % period)) % period
        if values[-offset] != template[template_index]:
            break
        length += 1
    return length


def alternating(values):
    if len(values) < PATTERN_LENGTH:
        return None
    last = values[-PATTERN_LENGTH:]
    if not all(last[i] != last[i - 1] for i in range(1, len(last))):
        return None
    length = periodic_suffix_length(values, 2)
    return {
        "type": "ÖRÜNTÜ", "pattern": "DÖNÜŞÜMLÜ", "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        # Mevcut mekanizmadaki bozulma senaryosu korunmuştur.
        "expected": last[-1]
    }


def paired(values):
    if len(values) < PATTERN_LENGTH:
        return None
    last = values[-PATTERN_LENGTH:]
    valid = last[0] == last[1] and last[2] == last[3] and last[0] != last[2]
    if not valid:
        return None
    length = periodic_suffix_length(values, 4)
    return {
        "type": "ÖRÜNTÜ", "pattern": "İKİLİ BLOK", "length": length,
        "sequence": values[-min(length, MAX_SEQUENCE_DISPLAY):],
        "expected": last[-1]
    }


def add_streak(signals, rule_id, label, values):
    result = streak(values)
    if not result:
        return
    signals.append({
        "ruleId": rule_id, "rule": label, "kind": "SERİ",
        "length": result["length"], "last": result["last"],
        "sequence": result["sequence"], "expected": result["expected"],
        "explanation": (
            f"Son {result['length']} maçta aralıksız {result['last']} oluştu. "
            f"Serinin bozulma senaryosu {result['expected']}."
        )
    })


def add_pattern(signals, rule_id, label, values, pair=False):
    result = paired(values) if pair else alternating(values)
    if not result:
        return
    signals.append({
        "ruleId": rule_id, "rule": label, "kind": "ÖRÜNTÜ",
        "length": result["length"], "pattern": result["pattern"],
        "sequence": result["sequence"], "expected": result["expected"],
        "explanation": (
            f"{result['length']} maçtır devam eden {result['pattern'].lower()} "
            f"örüntüsü: {sequence_text(result['sequence'])}. "
            f"Bozulma senaryosu {result['expected']}."
        )
    })


def add_analysis(signals, rule_id, label, values):
    add_streak(signals, rule_id, label, values)
    add_pattern(signals, rule_id, label, values)


# ============================================================
# 6+ OZEL SERILER (KARAR MEKANIZMASINDAN BAGIMSIZ)
# ============================================================

def special_run(history, kind):
    run = 0
    # Kaynak history listesi en yeniden eskiye sıralıdır; özel seri son maçtan geriye sayılır.
    for item in (history or []):
        result = score(item.get("finalScore"))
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
    special = []
    for side, history in (("EV", home_history), ("DEP", away_history)):
        for kind in ("KG YOK", "MS 0", "2-3 GOL YOK"):
            length = special_run(history, kind)
            if length >= SPECIAL_STREAK:
                special.append({
                    "side": side, "name": kind, "length": length,
                    "explanation": f"{side} takımının son {length} maçında {kind} koşulu gerçekleşti."
                })
    return special


# ============================================================
# MAC DURUMU VE TARIH
# ============================================================

def is_finished(match):
    code = str(match.get("statusCode") or "").strip().lower()
    status = str(match.get("status") or "").strip().lower()
    finished = {"final", "finished", "after_extra_time", "after_penalties", "ft", "aet", "pen", "completed"}
    return code in finished or status in finished


def parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def is_upcoming(match, now):
    if is_finished(match):
        return False
    match_date = parse_date(match.get("date"))
    if match_date is None:
        return False
    if match_date.tzinfo is None:
        match_date = match_date.replace(tzinfo=timezone.utc)
    return match_date >= now


# ============================================================
# ALTI PAZARIN TEK/CIFT BEKLENTISI
# ============================================================

def prediction_for_values(values):
    run = streak(values)
    if run:
        return {
            "expected": run["expected"], "kind": "SERİ", "length": run["length"],
            "last": run["last"], "sequence": run["sequence"], "weight": run["length"]
        }
    pattern = alternating(values)
    if pattern is None:
        pattern = paired(values)
    if pattern:
        return {
            "expected": pattern["expected"], "kind": "ÖRÜNTÜ", "length": pattern["length"],
            "last": values[-1], "sequence": pattern["sequence"],
            "pattern": pattern["pattern"], "weight": pattern["length"]
        }
    return None


def venue_own_values(history, team_name, venue, field):
    values = []
    for item in ordered(history):
        if venue == "home" and item.get("home") != team_name:
            continue
        if venue == "away" and item.get("away") != team_name:
            continue
        value = item.get(field)
        if value is not None:
            try:
                values.append(parity(int(value)))
            except (ValueError, TypeError):
                pass
    return values


def source_observation(source_name, values, group):
    if not values:
        return {
            "source": source_name, "group": group, "sampleCount": 0,
            "totalSampleCount": 0, "expected": None, "weight": 0,
            "summary": "Bu kaynak için kullanılabilir geçmiş veri yok."
        }
    recent = values[-RECENT_FORM_LIMIT:]
    odd_count, even_count = recent.count("TEK"), recent.count("ÇİFT")
    prediction = prediction_for_values(values)
    if prediction:
        expected, length = prediction["expected"], prediction["length"]
        if prediction["kind"] == "SERİ":
            summary = f"Son {length} maçta {prediction['last']} aralıksız oluştu. Serinin kırılma senaryosu {expected}."
        else:
            summary = f"{length} maçtır süren {prediction['pattern'].lower()} örüntüsünün bozulma senaryosu {expected}."
        weight = prediction["weight"]
    else:
        expected, weight, length = None, 0, 0
        summary = f"Son {len(recent)} maçta {odd_count} TEK, {even_count} ÇİFT sonuç var; yeterli seri veya örüntü yok."
    return {
        "source": source_name, "group": group, "sampleCount": len(recent),
        "totalSampleCount": len(values), "oddCount": odd_count, "evenCount": even_count,
        "expected": expected, "kind": prediction["kind"] if prediction else None,
        "length": length, "weight": weight,
        "sequence": recent[-MAX_SEQUENCE_DISPLAY:], "summary": summary
    }


def build_expectations(home_history, away_history, ref_history, home_team_name, away_team_name):
    markets = {
        "İY": [
            ("EV TAKIMIN MAÇLARINDA TOPLAM İY GOL", "EV TAKIMI", total_values(home_history, "halfTimeScore")),
            ("DEP TAKIMIN MAÇLARINDA TOPLAM İY GOL", "DEP TAKIMI", total_values(away_history, "halfTimeScore")),
            ("HAKEMİN MAÇLARINDA TOPLAM İY GOL", "HAKEM", total_values(ref_history, "halfTimeScore"))
        ],
        "İY EV": [
            ("EV TAKIMIN MAÇLARINDA EV SAHİBİ İY GOLLERİ", "EV TAKIMI", side_values(home_history, "halfTimeScore", "home")),
            ("EV TAKIMIN KENDİ SAHASINDA ATTIĞI İY GOLLER", "EV TAKIMI", venue_own_values(home_history, home_team_name, "home", "teamGoalsHT")),
            ("DEP TAKIMIN MAÇLARINDA EV SAHİBİ İY GOLLERİ", "DEP TAKIMI", side_values(away_history, "halfTimeScore", "home")),
            ("DEP TAKIMIN DEPLASMANDA YEDİĞİ İY GOLLER", "DEP TAKIMI", venue_own_values(away_history, away_team_name, "away", "opponentGoalsHT")),
            ("HAKEMİN MAÇLARINDA EV SAHİBİ İY GOLLERİ", "HAKEM", side_values(ref_history, "halfTimeScore", "home"))
        ],
        "İY DEP": [
            ("EV TAKIMIN MAÇLARINDA DEPLASMAN İY GOLLERİ", "EV TAKIMI", side_values(home_history, "halfTimeScore", "away")),
            ("EV TAKIMIN KENDİ SAHASINDA YEDİĞİ İY GOLLER", "EV TAKIMI", venue_own_values(home_history, home_team_name, "home", "opponentGoalsHT")),
            ("DEP TAKIMIN MAÇLARINDA DEPLASMAN İY GOLLERİ", "DEP TAKIMI", side_values(away_history, "halfTimeScore", "away")),
            ("DEP TAKIMIN DEPLASMANDA ATTIĞI İY GOLLER", "DEP TAKIMI", venue_own_values(away_history, away_team_name, "away", "teamGoalsHT")),
            ("HAKEMİN MAÇLARINDA DEPLASMAN İY GOLLERİ", "HAKEM", side_values(ref_history, "halfTimeScore", "away"))
        ],
        "MS": [
            ("EV TAKIMIN MAÇLARINDA TOPLAM MS GOL", "EV TAKIMI", total_values(home_history, "finalScore")),
            ("DEP TAKIMIN MAÇLARINDA TOPLAM MS GOL", "DEP TAKIMI", total_values(away_history, "finalScore")),
            ("HAKEMİN MAÇLARINDA TOPLAM MS GOL", "HAKEM", total_values(ref_history, "finalScore"))
        ],
        "MS EV": [
            ("EV TAKIMIN MAÇLARINDA EV SAHİBİ MS GOLLERİ", "EV TAKIMI", side_values(home_history, "finalScore", "home")),
            ("EV TAKIMIN KENDİ SAHASINDA ATTIĞI MS GOLLER", "EV TAKIMI", venue_own_values(home_history, home_team_name, "home", "teamGoalsFT")),
            ("DEP TAKIMIN MAÇLARINDA EV SAHİBİ MS GOLLERİ", "DEP TAKIMI", side_values(away_history, "finalScore", "home")),
            ("DEP TAKIMIN DEPLASMANDA YEDİĞİ MS GOLLER", "DEP TAKIMI", venue_own_values(away_history, away_team_name, "away", "opponentGoalsFT")),
            ("HAKEMİN MAÇLARINDA EV SAHİBİ MS GOLLERİ", "HAKEM", side_values(ref_history, "finalScore", "home"))
        ],
        "MS DEP": [
            ("EV TAKIMIN MAÇLARINDA DEPLASMAN MS GOLLERİ", "EV TAKIMI", side_values(home_history, "finalScore", "away")),
            ("EV TAKIMIN KENDİ SAHASINDA YEDİĞİ MS GOLLER", "EV TAKIMI", venue_own_values(home_history, home_team_name, "home", "opponentGoalsFT")),
            ("DEP TAKIMIN MAÇLARINDA DEPLASMAN MS GOLLERİ", "DEP TAKIMI", side_values(away_history, "finalScore", "away")),
            ("DEP TAKIMIN DEPLASMANDA ATTIĞI MS GOLLER", "DEP TAKIMI", venue_own_values(away_history, away_team_name, "away", "teamGoalsFT")),
            ("HAKEMİN MAÇLARINDA DEPLASMAN MS GOLLERİ", "HAKEM", side_values(ref_history, "finalScore", "away"))
        ]
    }
    expectations, details = {}, {}
    for market, sources in markets.items():
        group_votes = {name: {"TEK": 0, "ÇİFT": 0} for name in ("EV TAKIMI", "DEP TAKIMI", "HAKEM")}
        source_details = []
        for source_name, group, values in sources:
            observation = source_observation(source_name, values, group)
            source_details.append(observation)
            expected, weight = observation["expected"], observation["weight"]
            if expected and weight > group_votes[group][expected]:
                group_votes[group][expected] = weight
        votes = {"TEK": 0, "ÇİFT": 0}
        for group_vote in group_votes.values():
            votes["TEK"] += group_vote["TEK"]
            votes["ÇİFT"] += group_vote["ÇİFT"]
        if votes["TEK"] > votes["ÇİFT"]:
            decision = "TEK"
        elif votes["ÇİFT"] > votes["TEK"]:
            decision = "ÇİFT"
        else:
            decision = "DEĞİŞKEN"
        support_count = 0
        if decision != "DEĞİŞKEN":
            opposite = "ÇİFT" if decision == "TEK" else "TEK"
            support_count = sum(
                1 for group_vote in group_votes.values()
                if group_vote[decision] > group_vote[opposite] and group_vote[decision] > 0
            )
        expectations[market] = decision
        details[market] = {
            "decision": decision, "votes": votes, "groupVotes": group_votes,
            "sources": source_details, "supportCount": support_count,
            "conflict": votes["TEK"] > 0 and votes["ÇİFT"] > 0
        }
    return expectations, details


# ============================================================
# SADECE PARITEYLE UYUMLU SKOR KOMBİNASYONLARI
# ============================================================

def score_markets(ht_home, ht_away, ft_home, ft_away):
    return {
        "İY": ht_home + ht_away, "İY EV": ht_home, "İY DEP": ht_away,
        "MS": ft_home + ft_away, "MS EV": ft_home, "MS DEP": ft_away
    }


def generate_score_scenarios(expectations):
    fixed = {market: value for market, value in expectations.items() if value in ("TEK", "ÇİFT")}
    if not fixed:
        return [], {"available": False, "compatibleCount": 0,
                     "reason": "Altı pazarda da kesin TEK/ÇİFT kararı yok; skor senaryosu üretilmedi."}
    scenarios = []
    # Bu aralık yalnızca olası parite kombinasyonlarını listelemek içindir;
    # skor olasılığı, gol beklentisi veya sıralama hesabı yapılmaz.
    for ht_home in range(MAX_SCORE_GOALS + 1):
        for ht_away in range(MAX_SCORE_GOALS + 1):
            for ft_home in range(ht_home, MAX_SCORE_GOALS + 1):
                for ft_away in range(ht_away, MAX_SCORE_GOALS + 1):
                    values = score_markets(ht_home, ht_away, ft_home, ft_away)
                    if any(parity(values[market]) != expected for market, expected in fixed.items()):
                        continue
                    scenarios.append({
                        "halfTimeScore": f"{ht_home}-{ht_away}",
                        "finalScore": f"{ft_home}-{ft_away}",
                        "source": "PARİTE UYUMLU KOMBİNASYON",
                        "matchedMarkets": len(fixed),
                        "checkedMarkets": list(fixed.keys())
                    })
    return scenarios, {
        "available": bool(scenarios), "compatibleCount": len(scenarios),
        "fixedMarketCount": len(fixed), "maximumGoalsPerTeam": MAX_SCORE_GOALS,
        "reason": (
            "Listelenenler kesin TEK/ÇİFT kararlarıyla uyumlu skor kombinasyonlarıdır; "
            "olasılık tahmini veya sıralaması değildir. Aralık 0-6 gol ile sınırlıdır."
            if scenarios else "Belirlenen altı pazar kararlarıyla 0-6 gol aralığında uyumlu skor bulunamadı."
        )
    }


# ============================================================
# KURAL TARAMASI
# ============================================================

def analyze_match(match):
    home_history = match.get("homeMatches") or []
    away_history = match.get("awayMatches") or []
    ref_history = match.get("refMatches") or []
    signals = []

    # A1-A3: ilk yarı takım geçmişi
    for side, history in (("EV", home_history), ("DEP", away_history)):
        add_pattern(signals, f"A1_{side}", f"İY TOPLAM ÖRÜNTÜ ({side})", total_values(history, "halfTimeScore"))
    for side, history in (("EV", home_history), ("DEP", away_history)):
        add_analysis(signals, f"A2_{side}", f"İY TAKIM GOLÜ ({side})", own_values(history, "teamGoalsHT"))
    for side, history in (("EV", home_history), ("DEP", away_history)):
        add_streak(signals, f"A3_{side}", f"İY TOPLAM SERİ ({side})", total_values(history, "halfTimeScore"))

    # B1-B2: maç sonu takım geçmişi
    for side, history in (("EV", home_history), ("DEP", away_history)):
        add_pattern(signals, f"B1_{side}", f"MS TOPLAM ÖRÜNTÜ ({side})", total_values(history, "finalScore"))
    for side, history in (("EV", home_history), ("DEP", away_history)):
        add_analysis(signals, f"B2_{side}", f"MS TAKIM GOLÜ ({side})", own_values(history, "teamGoalsFT"))

    # C1-C7: hakem geçmişi
    ref_ht = total_values(ref_history, "halfTimeScore")
    ref_ft = total_values(ref_history, "finalScore")
    add_analysis(signals, "C1", "HAKEM İY TOPLAM", ref_ht)
    add_analysis(signals, "C2", "HAKEM MS TOPLAM", ref_ft)
    add_analysis(signals, "C3", "HAKEM EV SAHİBİ İY GOL", side_values(ref_history, "halfTimeScore", "home"))
    add_analysis(signals, "C4", "HAKEM EV SAHİBİ MS GOL", side_values(ref_history, "finalScore", "home"))
    add_analysis(signals, "C5", "HAKEM DEPLASMAN İY GOL", side_values(ref_history, "halfTimeScore", "away"))
    add_analysis(signals, "C6", "HAKEM DEPLASMAN MS GOL", side_values(ref_history, "finalScore", "away"))
    add_pattern(signals, "C7", "HAKEM İY İKİLİ BLOK", ref_ht, pair=True)

    expectations, expectation_details = build_expectations(
        home_history, away_history, ref_history, match.get("home"), match.get("away")
    )
    scenarios, scenario_meta = generate_score_scenarios(expectations)
    special = collect_special_series(home_history, away_history)
    return {
        "signals": signals, "expectations": expectations,
        "expectationDetails": expectation_details,
        "scoreScenarios": scenarios, "scenarioAnalysis": scenario_meta,
        "specialSeries": special,
        "dataQuality": {
            "homeHistory": len(home_history), "awayHistory": len(away_history),
            "refereeHistory": len(ref_history)
        }
    }


# ============================================================
# 3x3 SISTEM SECIMI: YALNIZCA KURAL/PARITE CIKTILARI
# ============================================================

def build_system_predictions(matches, target_date):
    candidates = []
    turkey_timezone = timezone(timedelta(hours=3))
    for match in matches:
        match_datetime = parse_date(match.get("date"))
        if match_datetime is None:
            continue
        if match_datetime.tzinfo is None:
            match_datetime = match_datetime.replace(tzinfo=timezone.utc)
        if match_datetime.astimezone(turkey_timezone).date() != target_date:
            continue
        expectations = match.get("expectations") or {}
        fixed = [value for value in expectations.values() if value in ("TEK", "ÇİFT")]
        scenarios = match.get("scoreScenarios") or []
        if not fixed or not scenarios:
            continue
        details = match.get("expectationDetails") or {}
        support = sum(int((details.get(market) or {}).get("supportCount") or 0)
                      for market, value in expectations.items() if value in ("TEK", "ÇİFT"))
        signal_count = len(match.get("signals") or [])
        # Puan sadece kullanıcının seri/örüntü sinyali ve altı parite kararından oluşur.
        # Bu bir olasılık yüzdesi değildir.
        candidates.append({
            "id": match.get("id"), "date": match.get("date"),
            "country": match.get("country"), "league": match.get("league"),
            "home": match.get("home"), "away": match.get("away"),
            "fixedMarketCount": len(fixed), "signalCount": signal_count,
            "supportCount": support,
            "selectionBasis": "Yalnızca seri/örüntü sinyali ve kesin TEK/ÇİFT pazar sayısı",
            "reason": f"{signal_count} seri/örüntü sinyali ve 6 pazardan {len(fixed)} kesin karar."
        })
    candidates.sort(key=lambda item: (
        item["fixedMarketCount"], item["signalCount"], item["supportCount"], item.get("date") or ""
    ), reverse=True)
    maximum = SYSTEM_PREDICTION_GROUPS * SYSTEM_PICKS_PER_GROUP
    selected = candidates[:maximum]
    groups = []
    for index in range(SYSTEM_PREDICTION_GROUPS):
        picks = selected[index * SYSTEM_PICKS_PER_GROUP:(index + 1) * SYSTEM_PICKS_PER_GROUP]
        if picks:
            groups.append({"group": index + 1, "title": f"Grup {index + 1}", "matches": picks})
    return {
        "date": target_date.isoformat(), "targetCount": maximum,
        "selectedCount": len(selected), "groupCount": len(groups), "groups": groups,
        "note": "Seçim sıralaması yalnızca kullanıcının seri/örüntü sinyalleri ve kesin TEK/ÇİFT kararlarıyla yapılır; yüzde veya kazanma olasılığı değildir. Yeterli maç yoksa gruplar eksik kalır."
    }


# ============================================================
# ANA PROGRAM
# ============================================================

def main():
    if not SOURCE.exists():
        raise SystemExit("HATA: bulten.json bulunamadi.")
    try:
        with SOURCE.open("r", encoding="utf-8") as file:
            matches = json.load(file)
    except json.JSONDecodeError as error:
        raise SystemExit(f"HATA: bulten.json JSON formati gecersiz: {error}")
    if not isinstance(matches, list):
        raise SystemExit("HATA: bulten.json liste formatinda degil.")

    now = datetime.now(timezone.utc)
    results, upcoming_count, finished_count = [], 0, 0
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
        expectations = analysis["expectations"]
        has_expectation = any(value in ("TEK", "ÇİFT") for value in expectations.values())
        if not signals and not special and not has_expectation:
            continue
        series_signals = [item for item in signals if item.get("kind") == "SERİ"]
        pattern_signals = [item for item in signals if item.get("kind") == "ÖRÜNTÜ"]
        signal_count = len(signals)  # 6+ özel seriler karar/sinyal puanına dahil değildir.
        results.append({
            "id": match.get("id"), "date": match.get("date"),
            "country": match.get("country"), "league": match.get("league"),
            "home": match.get("home"), "away": match.get("away"),
            "referee": match.get("referee"),
            "expectations": expectations,
            "expectationDetails": analysis["expectationDetails"],
            "scoreScenarios": analysis["scoreScenarios"],
            "scenarioAnalysis": analysis["scenarioAnalysis"],
            "signals": signals, "specialSeries": special,
            "signalCount": signal_count,
            "seriesCount": len(series_signals), "patternCount": len(pattern_signals),
            "maxSeriesLength": max([item.get("length", 0) for item in series_signals] + [0]),
            "maxPatternLength": max([item.get("length", 0) for item in pattern_signals] + [0]),
            "summary": (
                f"{signal_count} seri/örüntü sinyali tespit edildi. "
                f"{len(series_signals)} seri ve {len(pattern_signals)} örüntü bulgusu var. "
                f"Altı pazardan {sum(v in ('TEK', 'ÇİFT') for v in expectations.values())} tanesi kesin."
            ),
            "dataQuality": analysis["dataQuality"]
        })

    results.sort(key=lambda item: (
        item["signalCount"], item["maxSeriesLength"], item["maxPatternLength"], item.get("date") or ""
    ), reverse=True)
    turkey_timezone = timezone(timedelta(hours=3))
    target_date = now.astimezone(turkey_timezone).date()
    system_predictions = build_system_predictions(results, target_date)
    output = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "SportStatsAPI",
        "method": {
            "minimumStreak": MIN_STREAK,
            "patternLength": PATTERN_LENGTH,
            "minimumSpecialStreak": SPECIAL_STREAK,
            "ruleFamilyCount": 12,
            "scoreScenarioMethod": "Yalnızca altı pazarın kesin TEK/ÇİFT kararlarına uyan kombinasyonlar; gol ortalaması/Poisson/olasılık puanı yok.",
            "scoreScenarioGoalLimit": MAX_SCORE_GOALS,
            "systemGroups": SYSTEM_PREDICTION_GROUPS,
            "picksPerGroup": SYSTEM_PICKS_PER_GROUP,
            "excludedFactors": [
                "favori/deplasman üstünlüğü", "takım gücü", "puan durumu", "form puanı",
                "oranlar", "gol ortalaması", "Poisson", "beklenen gol", "skor olasılığı"
            ],
            "note": "Karar mekanizması yalnızca mevcut seri/örüntü kuralları ile altı TEK/ÇİFT pazarından oluşur. 6+ özel seriler ayrı bilgi olarak gösterilir ve seçim puanına katılmaz. DEĞİŞKEN sonuç zorla TEK/ÇİFT'e çevrilmez."
        },
        "summary": {
            "sourceMatches": len(matches), "finishedMatches": finished_count,
            "upcomingMatches": upcoming_count, "matchesWithSignals": len(results),
            "totalSignals": sum(item["signalCount"] for item in results),
            "systemPredictionCount": system_predictions["selectedCount"]
        },
        "systemPredictions": system_predictions,
        "matches": results
    }
    temp = OUTPUT.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as file:
        json.dump(output, file, ensure_ascii=False, indent=2)
    temp.replace(OUTPUT)
    print("=" * 60)
    print("ANALIZ MOTORU TAMAMLANDI")
    print(f"Kaynak mac: {len(matches)}")
    print(f"Tamamlanan mac: {finished_count}")
    print(f"Gelecek mac: {upcoming_count}")
    print(f"Sinyal bulunan mac: {len(results)}")
    print(f"Toplam sinyal: {output['summary']['totalSignals']}")
    print(f"3x3 sistem secimi: {system_predictions['selectedCount']}/9")
    print("analiz.json kaydedildi.")
    print("=" * 60)


if __name__ == "__main__":
    main()
