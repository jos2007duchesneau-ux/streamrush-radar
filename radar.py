#!/usr/bin/env python3
"""StreamRush Radar — surveillance des clips Twitch, 100 % API officielle Twitch (Helix, jeton d'application).

À chaque passage (~30 min) :
 1. Streamers suivis = liste fixe (streamers.txt) + streamers ÉMERGENTS découverts parmi les lives les plus regardés des
    catégories IRL / Just Chatting (Get Streams) — total plafonné à 50.
 2. Clips des 48 dernières heures de chacun (Get Clips), vues relevées et historisées (data/clips.json).
 3. Classement (data/ranking.json, RANKING.md) :
    • vitesse ACTUELLE = vues gagnées entre les deux derniers relevés ÷ heures écoulées (pas la moyenne depuis la création) ;
    • vues totales, fraîcheur (décroissance), catégorie IRL / Just Chatting, indices d'humour et de partage dans le titre,
      malus gameplay, autorisation de republication (authorized.txt) ;
    • rien n'est téléchargé ici. Coût : ~60 requêtes par passage (limite Twitch : 800/min)."""
import datetime as dt, json, math, os, re, urllib.error, urllib.parse, urllib.request
from pathlib import Path

def _list(f):
    out = [l.split("#")[0].strip().lower() for l in Path(f).read_text().splitlines()] if Path(f).exists() else []
    return [x for x in out if re.fullmatch(r"[a-z0-9_]{3,25}", x)]

FIXED, AUTH = _list("streamers.txt"), set(_list("authorized.txt"))
TRENDS = json.loads(Path("trends.json").read_text()).get("factors", {}) if Path("trends.json").exists() else {}
CAMP = json.loads(Path("campaigns.json").read_text()) if Path("campaigns.json").exists() else {"windows": [], "after": {}}


def hms(x):
    return sum(int(p) * k for p, k in zip(reversed(x.split(":")), (1, 60, 3600)))
MAX_STREAMERS = 50
RAW_CID, RAW_SEC = os.environ.get("TWITCH_CLIENT_ID", ""), os.environ.get("TWITCH_CLIENT_SECRET", "")
CID, SEC = RAW_CID.strip().strip('"').strip("'").strip(), RAW_SEC.strip().strip('"').strip("'").strip()
DATA = Path("data"); DATA.mkdir(exist_ok=True)
IRL_GAMES = {"509658": "Just Chatting", "509672": "IRL", "518203": "Sports", "26936": "Music", "417752": "Talk Shows & Podcasts"}
HUMOR = re.compile(r"(lmao|lmfao|😭|💀|😂|🤣|wtf|crazy|insane|bro|nah|funny|hilarious|caught|exposed|fail|scared|screams?|"
                   r"rizz|girl|date|crush|awkward|cringe|prank|reacts?|reaction|why|what|omg|no way|lost it|w |L |speechless)", re.I)
SHARE = re.compile(r"(\?|!|😭|💀|😂|first time|never|finally|caught|exposed|meets?|vs\.?|with |and )", re.I)


def req(url, data=None, headers=None):
    h = {"User-Agent": "StreamRushRadar/1.1 (+https://github.com/jos2007duchesneau-ux/streamrush-radar)", **(headers or {})}
    r = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            return json.loads(f.read())
    except urllib.error.HTTPError as e:   # journal sans secret : chemin de l'URL + message de Twitch
        raise SystemExit(f"Twitch {e.code} sur {urllib.parse.urlparse(url).path} : {e.read()[:300].decode(errors='replace')}")


def status(**kw):
    (DATA / "status.json").write_text(json.dumps(kw, ensure_ascii=False, indent=1))


def iso(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00"))


def main():
    now = dt.datetime.now(dt.timezone.utc); ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not CID or not SEC:
        status(ok=False, at=ts, error="secrets absents"); print("Secrets absents"); return
    swapped = False
    try:
        try:
            tok = req("https://id.twitch.tv/oauth2/token", {"client_id": CID, "client_secret": SEC, "grant_type": "client_credentials"})["access_token"]
            cid = CID
        except SystemExit:
            # TEMPORAIRE : secrets inversés dans GitHub. À retirer dès que Joseph les a remis dans les bonnes cases
            # (status.json « secrets_inverses » passe alors à false).
            tok = req("https://id.twitch.tv/oauth2/token", {"client_id": SEC, "client_secret": CID, "grant_type": "client_credentials"})["access_token"]
            cid, swapped = SEC, True
    except SystemExit as e:
        status(ok=False, at=ts, error="Twitch a refusé les identifiants : " + str(e)[:160]); print(e); return
    H = {"Client-Id": cid, "Authorization": f"Bearer {tok}"}

    # 1) streamers émergents : lives les plus regardés en IRL / Just Chatting (anglais), hors liste fixe
    emerging = {}
    for gid in ("509672", "509658"):
        for s in req(f"https://api.twitch.tv/helix/streams?game_id={gid}&language=en&first=50", headers=H)["data"]:
            lg = s["user_login"].lower()
            if lg not in FIXED and s["viewer_count"] >= 1500:
                emerging[lg] = max(emerging.get(lg, 0), s["viewer_count"])
    prev = json.loads((DATA / "emerging.json").read_text()) if (DATA / "emerging.json").exists() else {}
    for lg, v in emerging.items():                       # mémoire 7 jours des streamers découverts
        prev[lg] = {"viewers": max(v, prev.get(lg, {}).get("viewers", 0)), "seen": ts}
    cutoff7 = (now - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = {k: v for k, v in prev.items() if v["seen"] >= cutoff7}
    (DATA / "emerging.json").write_text(json.dumps(prev, indent=1))
    extra = [k for k, _ in sorted(prev.items(), key=lambda x: -x[1]["viewers"])][:max(0, MAX_STREAMERS - len(FIXED))]
    logins = (FIXED + [x for x in extra if x not in FIXED])[:MAX_STREAMERS]

    users = {}
    for i in range(0, len(logins), 100):
        q = "&".join(f"login={x}" for x in logins[i:i + 100])
        users.update({u["login"]: u["id"] for u in req(f"https://api.twitch.tv/helix/users?{q}", headers=H)["data"]})

    # 2) clips des 48 dernières heures
    since = (now - dt.timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist = json.loads((DATA / "clips.json").read_text()) if (DATA / "clips.json").exists() else {}
    for login, bid in users.items():
        cur = None
        for _ in range(2):
            url = f"https://api.twitch.tv/helix/clips?broadcaster_id={bid}&started_at={since}&first=50" + (f"&after={cur}" if cur else "")
            r = req(url, headers=H)
            for c in r["data"]:
                h = hist.setdefault(c["id"], {"login": login, "title": c["title"][:100], "created_at": c["created_at"],
                                              "duration": c["duration"], "url": c["url"], "game_id": c.get("game_id"),
                                              "thumbnail": c.get("thumbnail_url"), "samples": []})
                h["video_id"], h["vod_offset"] = c.get("video_id"), c.get("vod_offset")
                h["samples"] = (h["samples"] + [[ts, c["view_count"]]])[-60:]
            cur = r.get("pagination", {}).get("cursor")
            if not cur:
                break
    cutoff = (now - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist = {k: v for k, v in hist.items() if v["created_at"] >= cutoff}
    (DATA / "clips.json").write_text(json.dumps(hist, ensure_ascii=False))

    # 3) classement
    rows = []
    for k, v in hist.items():
        s = v["samples"]
        if not s or s[-1][0] != ts or not 10 <= v["duration"] <= 62:
            continue
        views = s[-1][1]
        if views < 500 and v["login"] not in AUTH:      # trop peu de vues pour juger (évite les extrapolations de clips neufs)
            continue
        age_h = max(0.25, (now - iso(v["created_at"])).total_seconds() / 3600)
        # vitesse ACTUELLE : relevé précédent espacé d'au moins 20 min ; sinon (clip tout neuf) vues / âge si < 3 h
        vel, basis = None, "aucun relevé précédent"
        for t0, v0 in reversed(s[:-1]):
            dh = (now - iso(t0)).total_seconds() / 3600
            if dh >= 0.33:
                vel, basis = (views - v0) / dh, f"Δ sur {dh:.1f} h"; break
        if vel is None and age_h <= 3 and views >= 300:
            vel, basis = views / max(age_h, 1.0), "clip neuf (< 3 h) : vues ÷ âge (≥ 1 h)"
        vel = vel or 0.0
        irl = v.get("game_id") in IRL_GAMES
        humor = len(HUMOR.findall(v["title"])); share = len(SHARE.findall(v["title"]))
        fresh = math.exp(-age_h / 24)                      # fraîcheur : ~0,37 à 24 h, ~0,14 à 48 h
        auth = v["login"] in AUTH and v["created_at"] >= CAMP.get("after", {}).get(v["login"], "")
        trend = TRENDS.get(v["login"], 1.0)                 # potentiel mesuré sur YouTube Shorts (veille quotidienne)
        score = (math.log1p(vel) * 3 + math.log1p(views) * 1.2) * (0.4 + fresh) * (1.35 if irl else 0.8) \
            * (1 + 0.15 * min(humor, 3) + 0.08 * min(share, 3)) * (1.5 if auth else 1.0) * trend
        rows.append({"id": k, "login": v["login"], "title": v["title"], "views": views, "velocity_vph": round(vel, 1),
                     "velocity_basis": basis, "age_h": round(age_h, 1), "duration": v["duration"], "irl": irl,
                     "category": IRL_GAMES.get(v.get("game_id"), "jeu/autre"), "humor_hints": humor, "share_hints": share,
                     "authorized": auth, "yt_trend": trend, "url": v["url"], "thumbnail": v.get("thumbnail"), "score": round(score, 2)})
    # 3b) clips des fenêtres de campagne (VOD précises) : Get Videos -> Get Clips de la période -> filtre video_id + position
    camp_rows = []
    for w in CAMP.get("windows", []):
        try:
            bid = users.get(w["login"]) or req(f"https://api.twitch.tv/helix/users?login={w['login']}", headers=H)["data"][0]["id"]
            vids = req(f"https://api.twitch.tv/helix/videos?id={w['video_id']}", headers=H)["data"]
            if not vids:
                continue
            v0 = iso(vids[0]["created_at"]); a, b = hms(w["start"]), hms(w["end"])
            s0 = (v0 + dt.timedelta(seconds=a - 600)).strftime("%Y-%m-%dT%H:%M:%SZ"); s1 = (v0 + dt.timedelta(seconds=b + 600)).strftime("%Y-%m-%dT%H:%M:%SZ")
            cur = None
            for _ in range(4):
                r = req(f"https://api.twitch.tv/helix/clips?broadcaster_id={bid}&started_at={s0}&ended_at={s1}&first=100" + (f"&after={cur}" if cur else ""), headers=H)
                for c in r["data"]:
                    off = c.get("vod_offset")
                    if c.get("video_id") == w["video_id"] and off is not None and a <= off <= b and 10 <= c["duration"] <= 62:
                        camp_rows.append({"id": c["id"], "login": w["login"], "title": c["title"][:100], "views": c["view_count"],
                                          "vod_offset": off, "duration": c["duration"], "campaign": w["campaign"], "tags": w["tags"],
                                          "created_at": c["created_at"], "url": c["url"], "yt_trend": TRENDS.get(w["login"], 1.0)})
                cur = r.get("pagination", {}).get("cursor")
                if not cur:
                    break
        except SystemExit as e:
            print("fenêtre", w["login"], e)
    camp_rows.sort(key=lambda r: -r["views"] * r["yt_trend"])
    (DATA / "campaign_clips.json").write_text(json.dumps({"updated": ts, "clips": camp_rows[:150]}, ensure_ascii=False, indent=1))
    rows.sort(key=lambda r: -r["score"])
    per = {}                                                   # diversité : au plus 2 clips par streamer dans le top général
    rows = [r for r in rows if r["authorized"] or per.setdefault(r["login"], []).append(1) or len(per[r["login"]]) <= 2]
    auth_rows = [r for r in rows if r["authorized"]]
    (DATA / "ranking.json").write_text(json.dumps({"updated": ts, "streamers": len(users), "top": rows[:80],
                                                   "top_authorized": auth_rows[:40]}, ensure_ascii=False, indent=1))

    def table(rs, n):
        L = ["| # | Streamer | Clip | Vues | Vitesse actuelle | Âge | Catégorie | Autorisé |", "|---|---|---|---|---|---|---|---|"]
        L += [f"| {i+1} | {r['login']} | [{(r['title'][:48] or '(sans titre)').replace('|', '/')}]({r['url']}) | {r['views']} | "
              f"{r['velocity_vph']}/h ({r['velocity_basis']}) | {r['age_h']} h | {r['category']} | {'✅' if r['authorized'] else '—'} |"
              for i, r in enumerate(rs[:n])]
        return L
    md = [f"# Radar StreamRush — {ts}", "", f"{len(users)} streamers suivis ({len(FIXED)} fixes + {len(users) - len(FIXED)} émergents), "
          f"{len(rows)} clips classés.", "", "## Meilleur potentiel (tous streamers)", *table(rows, 30), "",
          "## Créateurs AUTORISÉS (republication permise par écrit)", *table(auth_rows, 20), "",
          "## Fenêtres de campagne (clips des VOD autorisées, triés par vues × potentiel YouTube)",
          "| # | Streamer | Clip | Vues | Position VOD | Campagne | Hashtags |", "|---|---|---|---|---|---|---|",
          *[f"| {i+1} | {r['login']} | [{(r['title'][:48] or '(sans titre)').replace('|', '/')}]({r['url']}) | {r['views']} | "
            f"{r['vod_offset'] // 3600}:{r['vod_offset'] % 3600 // 60:02d}:{r['vod_offset'] % 60:02d} | {r['campaign']} | {r['tags']} |"
            for i, r in enumerate(camp_rows[:25])], "",
          "## Streamers émergents (lives IRL / Just Chatting)", ", ".join(extra[:35]) or "—"]
    Path("RANKING.md").write_text("\n".join(md), encoding="utf-8")
    status(ok=True, at=ts, campaign_clips=len(camp_rows), streamers=len(users), emerging=len(users) - len(FIXED), clips_ranked=len(rows), secrets_inverses=swapped)
    print(f"{len(users)} streamers ({len(users) - len(FIXED)} émergents), {len(rows)} clips classés ; secrets inversés : {swapped}")


if __name__ == "__main__":
    main()
