-- Live scoreboard upsert for nfl_scoreboard, one row per game that changed since the last poll.
--
-- ESPN's CDN can answer a poll with an older copy than the one before it, so the update is guarded to never move a
-- game backwards: a final game is never reopened, and a row from an earlier period doesn't overwrite a later one.

-- name: upsert_scoreboard
insert into nfl_scoreboard (gameid, season, week, game_datetime, game_state, game_status, period, gameclock, home_team, home_score, away_team, away_score)
    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict (gameid) do update set
                          game_datetime = excluded.game_datetime,
                          game_state = excluded.game_state,
                          game_status = excluded.game_status,
                          period = excluded.period,
                          gameclock = excluded.gameclock,
                          home_team = excluded.home_team,
                          home_score = excluded.home_score,
                          away_team = excluded.away_team,
                          away_score = excluded.away_score
        where nfl_scoreboard.game_state <> 'post'
          and excluded.period >= nfl_scoreboard.period;
