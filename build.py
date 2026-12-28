"""Build the fantasy dashboard into _site/. Use --update to pull new games from the NHL API first."""
import array, base64, csv, datetime, gzip, json, shutil, sys, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
API = "https://api-web.nhle.com/v1"
FIELDS = ("game,date,type,pid,name,pos,num,team,opp,home,toi,g,a,pm,pim,hits,sog,blk,gv,tk,"
          "evg,ppg,shg,eva,ppa,sha,sv,sa,ga,fo,dec,start").split(",")
NUMBERS = "toi g a pm pim hits sog blk gv tk evg ppg shg eva ppa sha sv sa ga fo".split()

def get(url):
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "nhl-dashboard"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))

def read(pattern):
    rows = []
    for path in sorted(ROOT.glob(pattern)):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", newline="", encoding="utf-8") as f:
            rows.extend(csv.DictReader(f))
    return rows

def write(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)

def seconds(toi):
    m, s = (toi or "0:00").split(":")
    return int(m) * 60 + int(s)

def strengths(pbp):
    """Even strength / power play / shorthanded goals and assists for each player, from play-by-play."""
    home_id = pbp["homeTeam"]["id"]
    out = {}
    for p in pbp.get("plays", []):
        if p.get("typeDescKey") != "goal" or p.get("periodDescriptor", {}).get("periodType") == "SO":
            continue
        d, code = p.get("details", {}), str(p.get("situationCode", "1551"))
        # situationCode: away goalie, away skaters, home skaters, home goalie
        away_g, away_s, home_s, home_g = (int(c) for c in code.zfill(4))
        away = away_s - (1 - away_g)   # don't count the extra attacker as a power play
        home = home_s - (1 - home_g)
        diff = home - away if d.get("eventOwnerTeamId") == home_id else away - home
        kind = "pp" if diff > 0 else "sh" if diff < 0 else "ev"
        for field, suffix in (("scoringPlayerId", "g"), ("assist1PlayerId", "a"), ("assist2PlayerId", "a")):
            if d.get(field):
                stats = out.setdefault(d[field], {})
                stats[kind + suffix] = stats.get(kind + suffix, 0) + 1
    return out

def parse_game(game, box, pbp):
    split = strengths(pbp)
    rows = []
    for side, other in (("homeTeam", "awayTeam"), ("awayTeam", "homeTeam")):
        groups = box.get("playerByGameStats", {}).get(side, {})
        for group in ("forwards", "defense", "goalies"):
            for p in groups.get(group, []):
                if not seconds(p.get("toi")):
                    continue
                row = dict.fromkeys(FIELDS, 0)
                row.update(game=game["id"], date=game["date"], type=game["type"], pid=p["playerId"], name=p["name"]["default"],
                    pos="G" if group == "goalies" else p.get("position", ""), num=p.get("sweaterNumber", ""),
                    team=box[side]["abbrev"], opp=box[other]["abbrev"], home=int(side == "homeTeam"), toi=seconds(p["toi"]), dec="")
                if group == "goalies":
                    row.update(sv=p.get("saves", 0), sa=p.get("shotsAgainst", 0), ga=p.get("goalsAgainst", 0),
                        dec=p.get("decision", ""), start=int(bool(p.get("starter"))), pim=p.get("pim", 0))
                else:
                    row.update(g=p.get("goals", 0), a=p.get("assists", 0), pm=p.get("plusMinus", 0), pim=p.get("pim", 0),
                        hits=p.get("hits", 0), sog=p.get("sog", p.get("shots", 0)), blk=p.get("blockedShots", 0),
                        gv=p.get("giveaways", 0), tk=p.get("takeaways", 0), fo=round(100 * p.get("faceoffWinningPctg", 0)))
                    row.update(split.get(p["playerId"], {}))
                rows.append(row)
    return rows

def season_start():
    today = datetime.date.today()
    return today.year if today.month >= 9 else today.year - 1

def teams_for(year, logs):
    return sorted({r["team"] for r in logs if int(r["game"]) // 1000000 == year})

def update_games(logs):
    start = season_start()
    have = {r["game"] for r in logs}
    teams = teams_for(start, logs) or teams_for(start - 1, logs)
    recent = str(datetime.date.today() - datetime.timedelta(days=3))
    finished = {}
    for team in teams:
        try:
            data = get(f"{API}/club-schedule-season/{team}/{start}{start+1}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        for g in data.get("games", []):
            if g.get("gameType") in (2, 3) and g.get("gameState") in ("OFF", "FINAL"):
                finished[str(g["id"])] = {"id": str(g["id"]), "date": g["gameDate"], "type": g["gameType"]}
        time.sleep(0.3)
    todo = [g for g in finished.values() if g["id"] not in have or g["date"] >= recent]
    path = ROOT / f"logs-{start}.csv"
    stored = {}
    for r in read(path.name):
        stored.setdefault(r["game"], []).append(r)
    added = 0
    for g in todo:
        try:
            rows = parse_game(g, get(f"{API}/gamecenter/{g['id']}/boxscore"), get(f"{API}/gamecenter/{g['id']}/play-by-play"))
        except urllib.error.HTTPError as e:
            print(f"::warning::Skipped game {g['id']} (HTTP {e.code})")
            continue
        if rows:
            stored[g["id"]] = rows
            added += 1
        time.sleep(0.2)
    print(f"Fetched {added} games")
    if added:
        write(path, FIELDS, [r for k in sorted(stored) for r in stored[k]])

def update_names(logs):
    """Full names and headshots from team rosters (the game logs only have "C. McDavid")."""
    path = ROOT / "players.csv"
    players = {r["pid"]: r for r in read("players.csv")}
    start = season_start()
    first = min(int(r["game"]) // 1000000 for r in logs)
    # The first run looks through every season; after that only the current rosters
    years = [start] if players else range(first, start + 1)
    for year in years:
        for team in teams_for(year, logs):
            try:
                data = get(f"{API}/roster/{team}/{year}{year+1}")
            except Exception as e:
                print(f"::warning::No roster for {team} {year}: {e}")
                continue
            for group in ("forwards", "defensemen", "goalies"):
                for p in data.get(group, []):
                    players[str(p["id"])] = {"pid": str(p["id"]), "headshot": p.get("headshot", ""),
                        "name": f'{p["firstName"]["default"]} {p["lastName"]["default"]}'}
            time.sleep(0.2)
    print(f"{len(players)} full player names")
    write(path, ["pid", "name", "headshot"], sorted(players.values(), key=lambda p: int(p["pid"])))

def build(standalone=False):
    logs = read("logs-*.csv*")
    logs.sort(key=lambda r: (r["date"], r["game"]))
    full = {r["pid"]: r for r in read("players.csv")}
    games, game_ix, teams, players, player_ix = [], {}, {}, [], {}
    # A shutout: no goals against, and the only goalie the team used
    goalies = {}
    for r in logs:
        if r["pos"] == "G":
            goalies[r["game"], r["team"]] = goalies.get((r["game"], r["team"]), 0) + 1
    cols = {k: array.array(t) for k, t in [("game", "H"), ("player", "H"), ("toi", "H"), ("team", "B"), ("opp", "B"), ("flags", "B")]
            + [(k, "b" if k == "pm" else "B") for k in NUMBERS[1:]]}
    decisions = {"": 0, "W": 1, "L": 2, "O": 3}
    for r in logs:
        gi = game_ix.get(r["game"])
        if gi is None:
            gi = game_ix[r["game"]] = len(games)
            games.append([int(r["game"]) // 1000000, int(r["type"]), r["date"]])
        pi = player_ix.get(r["pid"])
        if pi is None:
            pi = player_ix[r["pid"]] = len(players)
            players.append(None)
        info = full.get(r["pid"], {})
        # Later rows overwrite earlier ones, so position, number and team are the most recent
        players[pi] = [info.get("name") or r["name"], r["pos"], r["team"], r["num"], info.get("headshot", "")]
        shutout = r["pos"] == "G" and int(r["ga"]) == 0 and goalies[r["game"], r["team"]] == 1
        cols["game"].append(gi)
        cols["player"].append(pi)
        cols["team"].append(teams.setdefault(r["team"], len(teams)))
        cols["opp"].append(teams.setdefault(r["opp"], len(teams)))
        cols["flags"].append(int(r["home"]) | decisions.get(r["dec"], 0) << 1 | int(shutout) << 3 | int(r["start"]) << 4)
        for k in NUMBERS:
            v = int(float(r[k] or 0))
            cols[k].append(v if k in ("toi", "pm") else min(v, 255))
    meta = {"n": len(logs), "games": games, "teams": list(teams), "players": players, "updated": games[-1][2],
            "columns": [[k, c.typecode] for k, c in cols.items()]}
    if sys.byteorder == "big":
        for c in cols.values():
            c.byteswap()
    blobs = {"data.bin.gz": gzip.compress(b"".join(c.tobytes() for c in cols.values()), 6, mtime=0),
             "meta.json.gz": gzip.compress(json.dumps(meta, separators=(",", ":")).encode(), 6, mtime=0)}
    out = ROOT / "_site"
    out.mkdir(exist_ok=True)
    for name, blob in blobs.items():
        (out / name).write_bytes(blob)
    shutil.copy(ROOT / "template.html", out / "index.html")
    if standalone:
        inline = "<script>window.INLINE=" + json.dumps({k: base64.b64encode(v).decode() for k, v in blobs.items()}) + "</script>"
        html = (ROOT / "template.html").read_text(encoding="utf-8")
        (out / "preview.html").write_text(html.replace("<!--INLINE-->", inline), encoding="utf-8")
    print(f"{len(logs)} player games through {meta['updated']}")

if __name__ == "__main__":
    if "--update" in sys.argv:
        logs = read("logs-*.csv*")
        update_games(logs)
        update_names(read("logs-*.csv*"))
    build("--standalone" in sys.argv)
