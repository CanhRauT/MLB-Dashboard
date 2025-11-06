import requests
import pandas as pd
from sqlalchemy import create_engine

# ========================
# 1. Connect to PostgreSQL
# ========================
engine = create_engine("postgresql://postgres:3369@localhost/mlb")
SHOW_TABLES = False

# ========================
# 2. Fetch all games in a season
# ========================
def get_season_games(season, start_date, end_date):
    """
    Fetch all final regular-season games for a given season and date range.
    """
    url = (f"https://statsapi.mlb.com/api/v1/schedule?"
           f"sportId=1&season={season}&startDate={start_date}&endDate={end_date}&gameType=R")
    r = requests.get(url, timeout=15)
    data = r.json()
    games = []

    for d in data.get("dates", []):
        for g in d.get("games", []):
            status = g.get("status", {})
            detailed_state = status.get("detailedState")
            if detailed_state != "Final":
                continue

            teams_obj = g.get("teams", {})
            home_obj = teams_obj.get("home", {})
            away_obj = teams_obj.get("away", {})

            games.append({
                "gamepk": g.get("gamePk"),
                "date": (g.get("gameDate") or "")[:10],
                "home_team": home_obj.get("team", {}).get("name"),
                "away_team": away_obj.get("team", {}).get("name"),
                "home_score": home_obj.get("score"),
                "away_score": away_obj.get("score"),
                "status": detailed_state,
                "venue": g.get("venue", {}).get("name"),
                "season": g.get("season"),
                "game_type": g.get("gameType")
            })

    return pd.DataFrame(games)

# ========================
# 3. Fetch Boxscores and Player Stats
# ========================
def get_boxscores_and_players(game_ids):
    """
    Fetch boxscores and player stats for a list of game IDs.
    Returns two DataFrames: all_boxscores, all_players
    """
    all_boxscores = []
    all_players = []

    for game_id in game_ids:
        url = f"https://statsapi.mlb.com/api/v1/game/{game_id}/boxscore"
        r = requests.get(url, timeout=15)
        box = r.json()

        for side in ["home", "away"]:
            t = box["teams"][side]
            team_name = t["team"]["name"]

            # Team-level stats
            s = t["teamStats"]["batting"]
            all_boxscores.append({
                "gamepk": game_id,
                "team_name": team_name,
                "side": side,
                "runs": s.get("runs"),
                "hits": s.get("hits"),
                "errors": t.get("errors", 0)
            })

            # Player-level stats
            for pid, p in t["players"].items():
                info = p["person"]
                stats = p.get("stats", {})
                batting = stats.get("batting", {})
                pitching = stats.get("pitching", {})

                all_players.append({
                    "gamepk": game_id,
                    "team_name": team_name,
                    "player_id": info["id"],
                    "player_name": info["fullName"],
                    "position": p.get("position", {}).get("abbreviation", ""),
                    "hits": batting.get("hits"),
                    "at_bats": batting.get("atBats"),
                    "runs": batting.get("runs"),
                    "home_runs": batting.get("homeRuns"),
                    "rbi": batting.get("rbi"),
                    "base_on_balls": batting.get("baseOnBalls"),
                    "strike_outs": batting.get("strikeOuts"),
                    "stolen_bases": batting.get("stolenBases"),
                    "era": pitching.get("era"),
                    "innings_pitched": pitching.get("inningsPitched")
                })

    df_boxscores = pd.DataFrame(all_boxscores)
    df_players = pd.DataFrame(all_players)
    return df_boxscores, df_players

# ========================
# 4. Main Routine
# ========================
SEASON = 2025
START_DATE = "2025-03-27"
END_DATE   = "2025-09-28"

# Fetch games
df_games = get_season_games(SEASON, START_DATE, END_DATE)
df_games.columns = [c.lower() for c in df_games.columns]
df_games = df_games.drop_duplicates(subset=['gamepk'])

if df_games.empty:
    print("⚠️ No final games found for the season.")
else:
    # Deduplicate against DB
    existing_games = pd.read_sql("SELECT gamepk FROM games", engine)
    existing_games.columns = [c.lower() for c in existing_games.columns]
    existing_ids = existing_games['gamepk'].tolist() if not existing_games.empty else []
    df_games = df_games[~df_games['gamepk'].isin(existing_ids)]

    if df_games.empty:
        print("⚠️ All fetched games already exist in the database.")
    else:
        with engine.begin() as conn:
            # Insert games in bulk
            df_games.to_sql("games", con=conn, if_exists="append", index=False, method='multi', chunksize=1000)
            print(f"✅ Inserted {len(df_games)} new games.")

            # Fetch all boxscores and players in bulk
            game_ids = df_games['gamepk'].tolist()
            df_boxscores, df_players = get_boxscores_and_players(game_ids)

            # Deduplicate boxscores against DB
            existing_box = pd.read_sql("SELECT gamepk, team_name, side FROM boxscores", conn)
            if not existing_box.empty:
                df_boxscores.columns = [c.lower() for c in df_boxscores.columns]
                existing_box.columns = [c.lower() for c in existing_box.columns]
                df_boxscores = df_boxscores.merge(existing_box, on=["gamepk","team_name","side"], how='left', indicator=True)
                df_boxscores = df_boxscores[df_boxscores['_merge']=='left_only'].drop(columns=['_merge'])

            # Deduplicate players against DB
            existing_players = pd.read_sql("SELECT gamepk, player_id FROM player_stats", conn)
            if not existing_players.empty:
                df_players.columns = [c.lower() for c in df_players.columns]
                existing_players.columns = [c.lower() for c in existing_players.columns]
                df_players = df_players.merge(existing_players, on=["gamepk","player_id"], how='left', indicator=True)
                df_players = df_players[df_players['_merge']=='left_only'].drop(columns=['_merge'])

            # Insert boxscores and players in bulk
            if not df_boxscores.empty:
                df_boxscores.to_sql("boxscores", con=conn, if_exists="append", index=False, method='multi', chunksize=1000)
            if not df_players.empty:
                df_players.to_sql("player_stats", con=conn, if_exists="append", index=False, method='multi', chunksize=1000)

        print(f"📦 Inserted {len(df_boxscores)} boxscores and {len(df_players)} player stats.")
