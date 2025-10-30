import requests
import time
import polars as pl


# é impossível levar em consideração o histórico de scores de um player no mesmo mapa
# (scores antigos são sobrescritos por scores novos). desse modo, é impossível reconstruir
# perfeitamente o pp histórico de um player. mas podemos fazer uma aproximação razoável, que
# piora quanto mais score improvements o player já fez ao longo do tempo.

# TODO: levar reweights em consideração (pode usar scraping da wiki)
# TODO: levar unranking em consideração
# ambos podem ser obtidos pela API de ranking requests

WEIGHT_COEFFICIENT = 0.965


def fetch_leaderboards():
    page = 1
    leaderboards_data = []

    while True:
        url = f"https://scoresaber.com/api/leaderboards?ranked=true&category=1&sort=0&unique=true&page={page}"
        response = requests.get(url)
        data = response.json()

        if not data["leaderboards"]:
            break

        for leaderboard in data["leaderboards"]:
            ranked_date_str = leaderboard["rankedDate"]
            if ranked_date_str:
                pretty_date = ranked_date_str.split("T")[0]
            else:
                pretty_date = "1970-01-01"

            leaderboards_data.append(
                {
                    "leaderboard_id": leaderboard["id"],
                    "ranked_date": pretty_date,
                    "stars": leaderboard["stars"],
                    "maxScore": leaderboard["maxScore"],
                }
            )
            print(
                f"[{leaderboard['id']}] ({leaderboard['stars']}) ranked on {pretty_date}: {leaderboard['songName']}"
            )

        page += 1
        time.sleep(0.5)

    if leaderboards_data:
        df = pl.DataFrame(leaderboards_data)
        df.write_parquet("leaderboards.parquet")


def fetch_scores(leaderboards: pl.DataFrame):
    scores_data = []
    players_data = {}

    for row in leaderboards.iter_rows():
        leaderboard_id = row[0]

        page = 1
        while True:
            url = f"https://scoresaber.com/api/leaderboard/by-id/{leaderboard_id}/scores?countries=BR&page={page}"
            response = requests.get(url)
            data = response.json()

            if "scores" not in data:
                break

            for score in data["scores"]:
                scores_data.append(
                    {
                        "leaderboard_id": leaderboard_id,
                        "player_id": score["leaderboardPlayerInfo"]["id"],
                        "baseScore": score["baseScore"],
                        "pp": score["pp"],
                        "timeSet": score["timeSet"],
                    }
                )

                players_data[score["leaderboardPlayerInfo"]["id"]] = {
                    "name": score["leaderboardPlayerInfo"]["name"],
                    "profilePicture": score["leaderboardPlayerInfo"]["profilePicture"],
                }

                print(
                    f"[{score['timeSet'].split('T')[0]}] {score["leaderboardPlayerInfo"]['name']} scored {score['pp']}pp on {leaderboard_id}"
                )

            if len(data["scores"]) < 12:
                break

            page += 1
            time.sleep(0.5)

    if scores_data:
        df = pl.DataFrame(scores_data)
        df.write_parquet(f"scores.parquet")

    if players_data:
        df_players = pl.DataFrame(
            [
                {
                    "player_id": pid,
                    "name": pdata["name"],
                    "profilePicture": pdata["profilePicture"],
                }
                for pid, pdata in players_data.items()
            ]
        )
        df_players.write_parquet("players.parquet")


def get_total_weighted_pp(pp_array: list[float], start_idx: int = 0) -> float:
    total = 0.0
    for idx, pp in enumerate(pp_array[start_idx:]):
        total += (WEIGHT_COEFFICIENT ** (idx + start_idx)) * pp
    return total


def calculate_pp_history(
    scores_df: pl.DataFrame,
):
    scores_df = scores_df.sort("timeSet")
    player_pps = {}
    daily_totals = []
    for idx, row in enumerate(scores_df.iter_rows()):

        player_id = row[1]
        pp = row[3]
        time_set = row[4].split("T")[0]

        if player_id not in player_pps:
            player_pps[player_id] = []

        player_pps[player_id].append(pp)

        # calculate total weighted pp for this player
        total_weighted_pp = get_total_weighted_pp(
            sorted(player_pps[player_id], reverse=True)
        )

        # Only append if this is a new best for this player on this date
        existing_idx = next(
            (
                i
                for i, d in enumerate(daily_totals)
                if d["date"] == time_set and d["player_id"] == player_id
            ),
            None,
        )

        if existing_idx is not None:
            if total_weighted_pp > daily_totals[existing_idx]["total_weighted_pp"]:
                daily_totals[existing_idx]["total_weighted_pp"] = total_weighted_pp
        else:
            daily_totals.append(
                {
                    "date": time_set,
                    "player_id": player_id,
                    "total_weighted_pp": total_weighted_pp,
                }
            )
    daily_totals_df = pl.DataFrame(daily_totals)
    daily_totals_df.write_parquet("daily_totals.parquet")
    # daily_totals_df.write_csv("daily_totals.csv")


if __name__ == "__main__":
    # fetch_leaderboards()

    # leaderboards_df = pl.read_parquet("leaderboards.parquet")
    # fetch_scores(leaderboards_df)

    # scores_df = pl.read_parquet("scores.parquet")
    players_df = pl.read_parquet("players.parquet")
    # calculate_pp_history(scores_df)

    daily_totals_df = pl.read_parquet("daily_totals.parquet")

    # for each date, print top players
    daily_ranking = {}
    dates = daily_totals_df.select("date").unique().sort("date")
    for date_row in dates.iter_rows():
        date = date_row[0]
        print(f"Top players on {date}:")
        daily_slice = daily_totals_df.filter(pl.col("date") == date)
        top_players = daily_slice.sort("total_weighted_pp", descending=True).head(10)
        for rank, player_row in enumerate(top_players.iter_rows(), start=1):
            player_id = player_row[1]
            total_pp = player_row[2]
            daily_ranking[player_id] = total_pp

        sorted_ranking = sorted(
            daily_ranking.items(), key=lambda x: x[1], reverse=True
        )[:50]
        for rank, (player_id, total_pp) in enumerate(sorted_ranking, start=1):
            player_info = players_df.filter(pl.col("player_id") == player_id).row(0)
            player_name = player_info[1] if player_info else "Unknown"
            print(f"{rank}. {player_name} - {total_pp:.2f} pp")
        print("\n")
