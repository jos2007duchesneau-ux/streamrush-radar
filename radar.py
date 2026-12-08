#!/usr/bin/env python3
"""StreamRush Radar — surveillance des nouveaux clips Twitch, 100 % API officielle Twitch (Helix, jeton d'application).
Toutes les 30 min : clips des dernières 48 h de chaque streamer suivi, vues, croissance (vues/heure depuis le passage
précédent). Écrit data/clips.json (historique) et data/ranking.json / RANKING.md (classement). Aucune vidéo téléchargée."""
import datetime as dt, json, os, urllib.error, urllib.parse, urllib.request
from pathlib import Path

STREAMERS = [l.strip().lower() for l in Path("streamers.txt").read_text().split() if l.strip() and not l.startswith("#")]
RAW_CID, RAW_SEC = os.environ.get("TWITCH_CLIENT_ID", ""), os.environ.get("TWITCH_CLIENT_SECRET", "")
CID, SEC = RAW_CID.strip().strip('"').strip("'").strip(), RAW_SEC.strip().strip('"').strip("'").strip()


def diag(name, raw, clean):
    """Diagnostic SANS révéler la valeur : longueurs, espaces/retours à la ligne, guillemets, caractères hors [a-z0-9]."""
    return {"secret": name, "longueur_brute": len(raw), "longueur_nettoyee": len(clean),
            "espaces_ou_retours_ligne": raw != raw.strip(), "guillemets": any(q in raw for q in "\"'"),
            "caracteres_inattendus": sum(1 for c in clean if not c.isalnum()), "majuscules": any(c.isupper() for c in clean)}
DATA = Path("data"); DATA.mkdir(exist_ok=True)


def req(url, data=None, headers=None):
    h = {"User-Agent": "StreamRushRadar/1.0 (+https://github.com/jos2007duchesneau-ux/streamrush-radar)", **(headers or {})}
    r = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            return json.loads(f.read())
    except urllib.error.HTTPError as e:   # journal sans secret : chemin de l'URL + message de Twitch
        raise SystemExit(f"Twitch {e.code} sur {urllib.parse.urlparse(url).path} : {e.read()[:300].decode(errors='replace')}")


def main():
    global CID, SEC
    if not CID or not SEC:
        print("Secrets TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET absents : rien à faire"); return
    def token(cid, sec):
        return req("https://id.twitch.tv/oauth2/token", {"client_id": cid, "client_secret": sec, "grant_type": "client_credentials"})["access_token"]
    try:
        try:
            tok = token(CID, SEC)
        except SystemExit:
            tok = token(SEC, CID)                 # secrets inversés dans GitHub : on essaie l'autre ordre
            CID, SEC = SEC, CID
            print("NOTE : TWITCH_CLIENT_ID et TWITCH_CLIENT_SECRET sont inversés dans GitHub ; ordre corrigé automatiquement")
    except SystemExit as e:                       # identifiants refusés : état lisible, pas d'échec répété toutes les 30 min
        print(json.dumps([diag("TWITCH_CLIENT_ID", RAW_CID, CID), diag("TWITCH_CLIENT_SECRET", RAW_SEC, SEC)], ensure_ascii=False))
        import hashlib   # empreinte du Client ID (identifiant public, pas un secret) pour savoir de quelle application il vient
        print("empreinte Client ID :", hashlib.sha256(CID.encode()).hexdigest()[:10])
        # 6 caractères d'empreinte SHA-256 du secret : impossible d'en déduire le secret (30 caractères aléatoires),
        # mais permet de vérifier que GitHub contient bien la valeur copiée depuis Twitch
        print("empreinte secret (6) :", hashlib.sha256(SEC.encode()).hexdigest()[:6])
        try:                                       # le Client ID existe-t-il ? (point d'accès public, sans secret)
            req("https://id.twitch.tv/oauth2/validate", headers={"Authorization": "OAuth invalid"})
        except SystemExit as v:
            print("contrôle validate (attendu 401) :", str(v)[:120])
        (DATA / "status.json").write_text(json.dumps({"ok": False, "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                      "error": "Twitch a refusé les identifiants de l'application (TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET) : " + str(e)[:160]}, ensure_ascii=False, indent=1))
        print(e); return
    H = {"Client-Id": CID, "Authorization": f"Bearer {tok}"}
    users = {}
    for i in range(0, len(STREAMERS), 100):
        q = "&".join(f"login={x}" for x in STREAMERS[i:i + 100])
        users.update({u["login"]: u["id"] for u in req(f"https://api.twitch.tv/helix/users?{q}", headers=H)["data"]})
    now = dt.datetime.now(dt.timezone.utc); since = (now - dt.timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist = json.loads((DATA / "clips.json").read_text()) if (DATA / "clips.json").exists() else {}
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for login, bid in users.items():
        cur = None
        for _ in range(3):
            url = f"https://api.twitch.tv/helix/clips?broadcaster_id={bid}&started_at={since}&first=50" + (f"&after={cur}" if cur else "")
            r = req(url, headers=H)
            for c in r["data"]:
                h = hist.setdefault(c["id"], {"login": login, "title": c["title"][:100], "created_at": c["created_at"],
                                              "duration": c["duration"], "url": c["url"], "vod_offset": c.get("vod_offset"),
                                              "game_id": c.get("game_id"), "samples": []})
                h["samples"] = (h["samples"] + [[ts, c["view_count"]]])[-60:]
            cur = r.get("pagination", {}).get("cursor")
            if not cur:
                break
    # nettoyage : on garde 7 jours
    cutoff = (now - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist = {k: v for k, v in hist.items() if v["created_at"] >= cutoff}
    (DATA / "clips.json").write_text(json.dumps(hist, ensure_ascii=False))
    rows = []
    for k, v in hist.items():
        s = v["samples"]
        if not s or s[-1][0] != ts:
            continue
        views = s[-1][1]
        age_h = max(0.25, (now - dt.datetime.fromisoformat(v["created_at"].replace("Z", "+00:00"))).total_seconds() / 3600)
        if len(s) >= 2:
            t0 = dt.datetime.fromisoformat(s[-2][0].replace("Z", "+00:00"))
            growth = (views - s[-2][1]) / max(0.25, (now - t0).total_seconds() / 3600)
        else:
            growth = views / age_h
        if not 10 <= v["duration"] <= 62:
            continue
        rows.append({"id": k, "login": v["login"], "title": v["title"], "views": views, "views_per_hour": round(growth, 1),
                     "age_h": round(age_h, 1), "duration": v["duration"], "url": v["url"],
                     "score": round(growth * 2 + views / age_h, 1)})
    rows.sort(key=lambda r: -r["score"])
    (DATA / "ranking.json").write_text(json.dumps({"updated": ts, "top": rows[:60]}, ensure_ascii=False, indent=1))
    L = [f"# Radar StreamRush — {ts}", "", "| # | Streamer | Clip | Vues | Vues/h | Âge (h) | Durée |", "|---|---|---|---|---|---|---|"]
    L += [f"| {i+1} | {r['login']} | [{r['title'][:50] or '(sans titre)'}]({r['url']}) | {r['views']} | {r['views_per_hour']} | {r['age_h']} | {r['duration']:.0f} s |"
          for i, r in enumerate(rows[:40])]
    Path("RANKING.md").write_text("\n".join(L), encoding="utf-8")
    (DATA / "status.json").write_text(json.dumps({"ok": True, "at": ts, "streamers": len(users), "clips_ranked": len(rows)}, indent=1))
    print(f"{len(users)} streamers, {len(rows)} clips classés")


if __name__ == "__main__":
    main()
