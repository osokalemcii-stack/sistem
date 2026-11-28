
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# ============================================================
# SPORTSTATSAPI - 25 LIG BULTEN TOPLAYICI
# GitHub Secret: SPORTSTATS_API_KEY
#
# Lig kodu (l7c vb.) once lig katalugundan sayisal ID'ye
# cevrilir. Maclar daha sonra league_id ile ayri ayri cekilir.
# Analiz motorunun bekledigi veri alanlari korunur.
# ============================================================

API_URL = "https://api.sportstatsapi.com/api/v1"
API_KEY = os.getenv("SPORTSTATS_API_KEY")

if not API_KEY:
    raise SystemExit("HATA: SPORTSTATS_API_KEY bulunamadi!")

TZ = ZoneInfo("Europe/Istanbul")

OUTPUT_FILE = Path("bulten.json")
HISTORY_FILE = Path("bulten_history.json")

# Gecmis maclar analiz icin, gelecek maclar bulten icin cekilir.
HISTORY_DAYS = 90
FUTURE_DAYS = 2
HISTORY_LIMIT = 12

# Dokumandaki limit: dakikada 5 istek.
REQUEST_DELAY = 12.5
PAGE_SIZE = 100
MAX_PAGES_PER_LEAGUE = 10

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}"
})

last_request_time = 0.0
api_call_count = 0

# Kodlar SportStatsAPI lig katalogundaki league_code degerleridir.
# Sayisal league_id degerleri calisma sirasinda katalogdan alinir.
LEAGUES = [
    ("l7c", "Türkiye", "Türkiye: Süper Lig"),
    ("l79", "Türkiye", "Türkiye: 1.Lig"),

    ("l30", "İngiltere", "İngiltere: Premier Lig"),
    ("l31", "İngiltere", "İngiltere: Championship"),

    ("l4b", "İtalya", "İtalya: Serie A"),
    ("l4a", "İtalya", "İtalya: Serie B"),

    ("l6t", "İspanya", "İspanya: La Liga"),
    ("l6s", "İspanya", "İspanya: La Liga 2"),

    ("l19", "Belçika", "Belçika: Pro Lig"),
    ("l5u", "Portekiz", "Portekiz: Liga Portugal"),
    ("l58", "Hollanda", "Hollanda: Eredivisie"),

    ("l3d", "Fransa", "Fransa: Ligue 1"),
    ("l3a", "Fransa", "Fransa: Ligue 2"),

    ("l3k", "Almanya", "Almanya: Bundesliga"),
    ("l3g", "Almanya", "Almanya: Bundesliga 2"),

    ("l3n", "Yunanistan", "Yunanistan: Super Lig"),
    ("l7x", "Rusya", "Rusya: Premier Lig"),
    ("l66", "Suudi Arabistan", "Suudi Arabistan: Pro Lig"),
    ("l67", "İskoçya", "İskoçya: Premier Ship"),
    ("l12", "Avusturya", "Avusturya: Bundesliga"),
    ("l13", "Azerbaycan", "Azerbaycan: Premier Lig"),
    ("l7k", "ABD", "ABD: MLS"),

    ("l3", "AVRUPA", "AVRUPA: Uefa Şampiyonlar Ligi"),
    ("l4", "AVRUPA", "AVRUPA: Uefa Avrupa Ligi"),
    ("laz", "AVRUPA", "AVRUPA: Uefa Konferans Ligi"),
]


def log(message):
    print(message, flush=True)


def normalize(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(
        char for char in value
        if not unicodedata.combining(char)
    )
    value = value.casefold()
    return re.sub(r"\s+", " ", value).strip()


def api_get(endpoint, params=None):
    global last_request_time, api_call_count

    elapsed = time.time() - last_request_time

    if last_request_time and elapsed < REQUEST_DELAY:
        time.sleep(REQUEST_DELAY - elapsed)

    response = session.get(
        API_URL + endpoint,
        params=params or {},
        timeout=45
    )

    last_request_time = time.time()
    api_call_count += 1

    if response.status_code == 401:
        raise RuntimeError(
            "API anahtari gecersiz veya eksik (401)."
        )

    if response.status_code == 403:
        raise RuntimeError(
            "API erisim izni yok (403). Plan/izin kontrol edilmeli."
        )

    if response.status_code == 429:
        raise RuntimeError(
            "API istek limiti doldu (429). Biraz sonra tekrar dene."
        )

    response.raise_for_status()

    payload = response.json()

    if not payload.get("success"):
        raise RuntimeError(
            f"API basarisiz cevap verdi: {payload}"
        )

    return payload.get("data", []), payload.get("meta", {})


def load_league_ids():
    log("SportStatsAPI lig katalogu aliniyor...")

    catalog, _ = api_get("/soccer/leagues")

    if not isinstance(catalog, list):
        raise RuntimeError(
            "Lig katalogu beklenen liste formatinda degil."
        )

    catalog_by_code = {}

    for league in catalog:
        code = str(league.get("code") or "").strip().lower()
        league_id = league.get("id")

        if code and league_id is not None:
            catalog_by_code[code] = league

    selected = {}

    for code, country, label in LEAGUES:
        found = catalog_by_code.get(code)

        if not found:
            log(f"  LIG KATALOGDA YOK: {label} ({code})")
            continue

        selected[int(found["id"])] = {
            "code": code,
            "country": country,
            "label": label,
            "api_name": (
                found.get("official_name")
                or found.get("name")
                or label
            )
        }

        log(
            f"  OK: {label} | kod={code} "
            f"| sayisal ID={found['id']}"
        )

    if not selected:
        raise RuntimeError(
            "25 hedef ligden hicbiri katalogda bulunamadi. "
            "Mevcut bulten korunuyor."
        )

    log(
        f"Katalogda bulunan hedef lig: "
        f"{len(selected)}/{len(LEAGUES)}"
    )

    return selected


def fetch_league_matches(
    league_id,
    league_info,
    date_from,
    date_to
):
    matches = []
    offset = 0

    for page_number in range(1, MAX_PAGES_PER_LEAGUE + 1):
        data, meta = api_get(
            "/soccer/matches",
            {
                "league_id": league_id,
                "date_from": date_from,
                "date_to": date_to,
                "limit": PAGE_SIZE,
                "offset": offset,
                "order": "asc"
            }
        )

        if not isinstance(data, list):
            raise RuntimeError(
                f"{league_info['label']}: mac cevabi liste degil."
            )

        for match in data:
            match = dict(match)
            match["_target_country"] = league_info["country"]
            match["_target_league"] = league_info["label"]
            match["_target_code"] = league_info["code"]
            matches.append(match)

        log(
            f"    Sayfa {page_number}: {len(data)} mac"
        )

        if not meta.get("has_more") or not data:
            break

        offset += len(data)

    else:
        raise RuntimeError(
            f"{league_info['label']}: sayfalama guvenlik sinirina "
            f"({MAX_PAGES_PER_LEAGUE}) ulasti."
        )

    return matches


def parse_score(value):
    if value is None or value == "":
        return None

    found = re.search(
        r"(\d+)\s*[-:]\s*(\d+)",
        str(value)
    )

    if not found:
        return None

    return int(found.group(1)), int(found.group(2))


def score_text(value):
    result = parse_score(value)

    if not result:
        return ""

    return f"{result[0]}-{result[1]}"


def match_is_finished(match):
    code = normalize(match.get("status_code"))
    status = normalize(match.get("status"))

    finished_codes = {
        "finished",
        "ft",
        "aet",
        "pen",
        "after_extra_time",
        "after_penalties",
        "final",
        "completed"
    }

    return code in finished_codes or status in finished_codes


def get_match_datetime(match):
    start_at = match.get("start_at")

    if start_at:
        try:
            value = datetime.fromisoformat(
                str(start_at).replace("Z", "+00:00")
            )

            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)

            return value.astimezone(TZ)
        except (ValueError, TypeError):
            pass

    start_date = str(match.get("start_date") or "")
    start_time = str(match.get("start_time") or "00:00")

    try:
        value = datetime.fromisoformat(
            f"{start_date[:10]}T{start_time[:8]}"
        )

        return value.replace(tzinfo=timezone.utc).astimezone(TZ)
    except (ValueError, TypeError):
        return None


def get_team_key(team):
    team = team or {}

    team_id = team.get("id")

    if team_id is not None:
        return "id_" + str(team_id)

    name = normalize(
        team.get("display_name") or team.get("name")
    )

    return "name_" + name if name else None


def get_team_name(team):
    team = team or {}

    return (
        team.get("display_name")
        or team.get("name")
        or "Bilinmiyor"
    )


def load_existing_history():
    if not HISTORY_FILE.exists():
        return {}

    try:
        with HISTORY_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)

        return data if isinstance(data, dict) else {}

    except (json.JSONDecodeError, OSError):
        log("UYARI: Eski gecmis dosyasi okunamadi; yeni gecmis olusturulacak.")
        return {}


def build_bulletin(all_matches, today, bulletin_end):
    # Aynı maçın tekrar gelmesini engelle.
    unique_matches = {}

    for match in all_matches:
        match_id = (
            match.get("id")
            or match.get("match_id")
        )

        if match_id is None:
            continue

        unique_matches[str(match_id)] = match

    matches = list(unique_matches.values())

    matches.sort(
        key=lambda item: (
            get_match_datetime(item)
            or datetime.min.replace(tzinfo=TZ)
        )
    )

    team_history = {}
    referee_history = {}
    bulletin = []

    for match in matches:
        home_team = match.get("home_team") or {}
        away_team = match.get("away_team") or {}

        home_key = get_team_key(home_team)
        away_key = get_team_key(away_team)

        home_name = get_team_name(home_team)
        away_name = get_team_name(away_team)

        referee = match.get("referee") or ""
        referee_key = normalize(referee)

        match_datetime = get_match_datetime(match)

        if not match_datetime:
            continue

        match_date = match_datetime.date()

        half_score = score_text(
            match.get("half_time_score")
        )

        full_score = score_text(
            match.get("full_time_score")
        )

        finished = match_is_finished(match)

        # Gecmis bilgileri, mac oynanmadan onceki verilerden olusur.
        home_matches = (
            list(reversed(team_history.get(home_key, [])[-HISTORY_LIMIT:]))
            if home_key else []
        )

        away_matches = (
            list(reversed(team_history.get(away_key, [])[-HISTORY_LIMIT:]))
            if away_key else []
        )

        ref_matches = (
            list(reversed(referee_history.get(referee_key, [])[-HISTORY_LIMIT:]))
            if referee_key else []
        )

        # Bultene sadece bugun ve sonraki iki gunu ekle.
        if today <= match_date <= bulletin_end:
            match_id = (
                match.get("id")
                or match.get("match_id")
            )

            bulletin.append({
                "id": f"ssa-{match_id}",
                "country": match["_target_country"],
                "league": match["_target_league"],
                "leagueCode": match["_target_code"],
                "date": match_datetime.strftime("%Y-%m-%d %H:%M"),
                "home": home_name,
                "away": away_name,
                "referee": referee or "Bilinmiyor",
                "status": "finished" if finished else "upcoming",
                "statusCode": match.get("status_code") or "",
                "halfTimeScore": half_score,
                "finalScore": full_score if finished else "",
                "homeMatches": home_matches,
                "awayMatches": away_matches,
                "refMatches": ref_matches
            })

        # Bitmis maclar, kendilerinden sonra oynanacak maclarin
        # takim ve hakem gecmisine eklenir.
        if not finished or not half_score or not full_score:
            continue

        half = parse_score(half_score)
        full = parse_score(full_score)

        if not half or not full:
            continue

        home_ht, away_ht = half
        home_ft, away_ft = full

        common = {
            "date": match_datetime.isoformat(),
            "home": home_name,
            "away": away_name,
            "halfTimeScore": half_score,
            "finalScore": full_score,
            "league": match["_target_league"],
            "referee": referee or "Bilinmiyor"
        }

        if home_key:
            team_history.setdefault(home_key, []).append({
                **common,
                "teamGoalsHT": home_ht,
                "opponentGoalsHT": away_ht,
                "teamGoalsFT": home_ft,
                "opponentGoalsFT": away_ft
            })

        if away_key:
            team_history.setdefault(away_key, []).append({
                **common,
                "teamGoalsHT": away_ht,
                "opponentGoalsHT": home_ht,
                "teamGoalsFT": away_ft,
                "opponentGoalsFT": home_ft
            })

        if referee_key:
            referee_history.setdefault(referee_key, []).append(common)

    # Analiz motoru icin takim gecmislerini arsivle.
    archive = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "SportStatsAPI",
        "teamHistory": team_history,
        "refereeHistory": referee_history
    }

    return bulletin, archive


def atomic_json_write(path, data):
    temporary = Path(str(path) + ".tmp")

    with temporary.open("w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, path)


def main():
    now = datetime.now(TZ)

    today = now.date()
    bulletin_end = today + timedelta(days=FUTURE_DAYS)
    history_start = today - timedelta(days=HISTORY_DAYS)

    date_from = history_start.isoformat()
    date_to = bulletin_end.isoformat()

    log("=" * 60)
    log("25 LIG GUNCEL BULTEN TOPLAYICI")
    log(f"Gecmis baslangici: {date_from}")
    log(f"Bulten bitisi: {date_to}")
    log("=" * 60)

    selected_leagues = load_league_ids()

    all_matches = []
    league_counts = {}

    for index, (league_id, info) in enumerate(
        selected_leagues.items(),
        start=1
    ):
        log(
            f"\n[{index}/{len(selected_leagues)}] "
            f"{info['label']} | ID={league_id}"
        )

        league_matches = fetch_league_matches(
            league_id,
            info,
            date_from,
            date_to
        )

        all_matches.extend(league_matches)

        if league_matches:
            league_counts[info["label"]] = len(league_matches)

        log(
            f"    Bu ligden alinan mac: {len(league_matches)}"
        )

    log("\nMac gecmisleri hazirlaniyor...")

    bulletin, archive = build_bulletin(
        all_matches,
        today,
        bulletin_end
    )

    # Hedef liglerden hic mac gelmezse eski bulteni silme.
    if not bulletin:
        raise RuntimeError(
            "Bultene yazilacak mac bulunamadi. "
            "Mevcut bulten.json korunuyor."
        )

    # ID kontrolu: ssa-None gibi hatali kayitlari engelle.
    invalid_ids = [
        item for item in bulletin
        if not item.get("id") or item["id"] == "ssa-None"
    ]

    if invalid_ids:
        raise RuntimeError(
            f"{len(invalid_ids)} macin ID bilgisi eksik. "
            "Dosyalar kaydedilmedi."
        )

    # Ayni mac ID'sinin iki kere yazilmasini engelle.
    ids = [item["id"] for item in bulletin]

    if len(ids) != len(set(ids)):
        raise RuntimeError(
            "Bultende tekrar eden mac ID'si bulundu. "
            "Dosyalar kaydedilmedi."
        )

    atomic_json_write(OUTPUT_FILE, bulletin)
    atomic_json_write(HISTORY_FILE, archive)

    league_result_counts = {}

    for match in bulletin:
        label = match["league"]
        league_result_counts[label] = (
            league_result_counts.get(label, 0) + 1
        )

    finished_count = sum(
        1 for item in bulletin
        if item["status"] == "finished"
    )

    upcoming_count = len(bulletin) - finished_count

    log("\n" + "=" * 60)
    log("BULTEN SONUCU")
    log(f"Katalogda bulunan lig: {len(selected_leagues)}/25")
    log(f"Mac cekilen lig: {len(league_counts)}")
    log(f"Toplam cekilen mac (gecmis dahil): {len(all_matches)}")
    log(f"Bultene yazilan mac: {len(bulletin)}")
    log(f"Tamamlanan mac: {finished_count}")
    log(f"Gelecek/canli mac: {upcoming_count}")
    log(f"API istek sayisi: {api_call_count}")

    log("\nBultendeki lig dagilimi:")

    for label in sorted(league_result_counts):
        log(
            f"  {label}: {league_result_counts[label]} mac"
        )

    log("\nJSON dosyalari basariyla kaydedildi.")
    log("=" * 60)


if __name__ == "__main__":
    main()
