"""ラウンド制でないモードの作りものの試合を、HenrikDev v4 の実際の答えと同じ形で（2026-12-25 に本番で確かめた形）。

- デスマッチ: 12 人の全員に別々の ``team_id``（ただの uuid）。``rounds.won`` はその人のキル数、``lost`` は 0、ラウンドは 1 つ、
  命中とダメージは全員 0。
- チームデスマッチ: Red と Blue。``rounds`` はチームのキル数（100–66）、ラウンドは 1 つ、命中とダメージはある。
- スカーミッシュ: ふつうのラウンド制だが、命中とダメージは全員 0。

名前は作りもの。HenrikDev へのモードつきの問い合わせに helpers.FakeFetch がこれを返す（tests/ui/serve.py でも見られる）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

JETT, SOVA = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
ASCENT = {"id": "7eaecc1b-4337-bbf6-6ab9-04b8f06b3319", "name": "Ascent"}
VANDAL = {"id": "9c82e19d-4575-0200-1a81-3eacf00cf872", "name": "Vandal", "type": "Weapon"}
#: フィクスチャのプレイヤー（ページの持ち主）と、ほかの 11 人。
ME = ("puuid-me", "Tester", "JP1")
OTHERS = tuple(
    (f"puuid-dm-{number}", name, "DM1")
    for number, name in enumerate(
        ("Sakura", "mochi", "Kitsune", "yuki", "Hikari", "Kaze", "Sora", "Tsubasa", "nagi", "Rin", "Aoi")
    )
)
#: デスマッチ 3 試合の（キル, デス, アシスト）。先頭が ME: 1 位、5 位、2 位。最後の人は途中で抜けた。
DEATHMATCHES = (
    ((40, 18, 4), 18, 26, 19, 30, 21, 27, 12, 34, 17, 26, 0),
    ((24, 27, 2), 40, 26, 19, 30, 21, 27, 12, 14, 17, 11, 0),
    ((39, 22, 5), 40, 26, 19, 30, 21, 27, 12, 14, 17, 11, 0),
)
DEATHMATCH = "bbbbbbbb-0000-4000-8000-000000000001"
TEAM_DEATHMATCH = "bbbbbbbb-0000-4000-8000-000000000101"
SKIRMISH = "bbbbbbbb-0000-4000-8000-000000000201"
#: 場所の名前のあるところ（フィクスチャのアセント）。
SPOTS = ((3981, -5939), (4489, -3014), (2050, -4450))


def _player(who: tuple, team: str, line: tuple, shots: tuple = (0, 0, 0), damage: int = 0, party: str = "") -> dict:
    kills, deaths, assists = line
    return {
        "puuid": who[0],
        "name": who[1],
        "tag": who[2],
        "team_id": team,
        "platform": "pc",
        "party_id": party or f"party-{who[0]}",
        "agent": {"id": JETT if who == ME else SOVA, "name": "Agent"},
        "stats": {
            "score": 200 * kills + 40 * assists,
            "kills": kills,
            "deaths": deaths,
            "assists": assists,
            "headshots": shots[0],
            "bodyshots": shots[1],
            "legshots": shots[2],
            "damage": {"dealt": damage, "received": damage and damage - 100},
        },
        "tier": {"id": 21, "name": "Ascendant 1"},
        "account_level": 120,
        "ability_casts": {"grenade": 0, "ability1": 0, "ability2": 0, "ultimate": 0},
        "economy": {"spent": {"overall": 0, "average": 0}, "loadout_value": {"overall": 0, "average": 0}},
    }


def _team(team: str, won: int, lost: int, winner: bool) -> dict:
    return {"team_id": team, "rounds": {"won": won, "lost": lost}, "won": winner, "premier_roster": None}


def _kills(players: list[dict], number: int = 0, most: int = 10**6) -> list[dict]:
    """それぞれのキル数だけのキル。相手は別のチームの人を順番に、最初のキルは最初のプレイヤー。"""
    found = []
    left = {player["puuid"]: player["stats"]["kills"] for player in players}
    while any(left.values()) and len(found) < most:
        for player in players:
            if not left[player["puuid"]]:
                continue
            left[player["puuid"]] -= 1
            foes = [other for other in players if other["team_id"] != player["team_id"]]
            victim, moment = foes[len(found) % len(foes)], 1000 * (len(found) + 1)
            at, stood = SPOTS[len(found) % 3], SPOTS[(len(found) + 1) % 3]
            found.append(
                {
                    "time_in_round_in_ms": moment,
                    "time_in_match_in_ms": moment,
                    "round": number,
                    "killer": {"puuid": player["puuid"], "name": player["name"], "tag": player["tag"]},
                    "victim": {"puuid": victim["puuid"], "name": victim["name"], "tag": victim["tag"]},
                    "assistants": [],
                    "location": {"x": at[0], "y": at[1]},
                    "weapon": VANDAL,
                    "secondary_fire_mode": False,
                    "player_locations": [
                        {"player": {"puuid": player["puuid"]}, "location": {"x": stood[0], "y": stood[1]}}
                    ],
                }
            )
    return found


def _round(number: int, winner: str, players: list[dict]) -> dict:
    return {
        "id": number,
        "result": "Elimination",
        "ceremony": "CeremonyDefault",
        "winning_team": winner,
        "plant": None,
        "defuse": None,
        "stats": [
            {
                "player": {"puuid": player["puuid"], "name": player["name"], "tag": player["tag"]},
                "stats": {
                    key: 0 if number else player["stats"][key] for key in ("score", "kills", "headshots", "bodyshots")
                }
                | {"legshots": 0},
                "economy": {"loadout_value": 0, "remaining": 0, "weapon": None, "armor": None},
            }
            for player in players
        ],
    }


def _match(match_id: str, queue: tuple, minutes: int, hours: float, players, teams, rounds, kills, now) -> dict:
    started = (now or datetime(2026, 11, 4, 12, 0, tzinfo=UTC)) - timedelta(hours=hours)
    return {
        "metadata": {
            "match_id": match_id,
            "map": ASCENT,
            "game_length_in_ms": minutes * 60000,
            "started_at": started.isoformat().replace("+00:00", "Z"),
            "is_completed": True,
            "queue": {"id": queue[0], "name": queue[1], "mode_type": queue[2]},
            "season": {"id": "", "short": "e11a6"},
            "platform": "pc",
            "region": "ap",
            "cluster": "Tokyo",
        },
        "players": players,
        "teams": teams,
        "rounds": rounds,
        "kills": kills,
    }


def deathmatches(now: datetime | None = None) -> list[dict]:
    found = []
    for number, (mine, *kills) in enumerate(DEATHMATCHES):
        lines = [(ME, mine), *((who, (count, 20, 2)) for who, count in zip(OTHERS, kills, strict=True))]
        players = [
            _player(who, f"{index:08d}-aaaa-5bbb-8ccc-dddddddddddd", line, party="party-two" if index in (4, 5) else "")
            for index, (who, line) in enumerate(lines)
        ]
        best = max(player["stats"]["kills"] for player in players)
        teams = [
            _team(player["team_id"], player["stats"]["kills"], 0, player["stats"]["kills"] == best)
            for player in players
        ]
        found.append(
            _match(
                f"bbbbbbbb-0000-4000-8000-{number + 1:012d}",
                ("deathmatch", "Deathmatch", "Deathmatch"),
                6,
                number + 1,
                players,
                teams,
                [_round(0, teams[0]["team_id"], players)],
                _kills(players),
                now,
            )
        )
    return found


def team_deathmatches(now: datetime | None = None) -> list[dict]:
    kills = {"Red": (19, 30, 19, 16, 16), "Blue": (24, 14, 11, 10, 7)}
    who = (ME, *OTHERS)
    players = [
        _player(who[index + 5 * (team == "Blue")], team, (count, 16, 5), (10, 28, 2), 3000)
        for team, counts in kills.items()
        for index, count in enumerate(counts)
    ]
    return [
        _match(
            TEAM_DEATHMATCH,
            ("hurm", "Team Deathmatch", "HURM"),
            6,
            2,
            players,
            [_team("Red", 100, 66, True), _team("Blue", 66, 100, False)],
            [_round(0, "Red", players)],
            _kills(players),
            now,
        )
    ]


def skirmishes(now: datetime | None = None) -> list[dict]:
    who = (ME, *OTHERS)
    players = [
        _player(who[0], "Red", (13, 10, 3), party="party-two"),
        _player(who[1], "Red", (8, 13, 3), party="party-two"),
        _player(who[2], "Blue", (10, 10, 5)),
        _player(who[3], "Blue", (13, 11, 2)),
    ]
    rounds = [_round(number, "Red" if number % 2 == 0 else "Blue", players) for number in range(19)]
    kills = []
    for number in range(19):  # ラウンドごとに、勝った側の 2 人が 1 キルずつ
        side = players[:2] if number % 2 == 0 else players[2:]
        foes = players[2:] if number % 2 == 0 else players[:2]
        one = [dict(player, stats={"kills": 1}) for player in side] + [dict(foe, stats={"kills": 0}) for foe in foes]
        kills += _kills(one, number)
    return [
        _match(
            SKIRMISH,
            ("skirmish_2v2", "Skirmish", "Skirmish"),
            6,
            3,
            players,
            [_team("Red", 10, 9, True), _team("Blue", 9, 10, False)],
            rounds,
            kills,
            now,
        )
    ]


#: HenrikDev の ``mode=`` -> その試合の一覧。
LISTS = {"deathmatch": deathmatches, "teamdeathmatch": team_deathmatches}


def every(now: datetime | None = None) -> list[dict]:
    return [*deathmatches(now), *team_deathmatches(now), *skirmishes(now)]
