-- Daily roster update for fantasy_rosters. Each team's roster is replaced outright: a delete then a fresh
-- insert is the only way to drop players who were released, since they don't appear in the provider's data.
--
-- Mirrors springapi's upserts/fantasy_rosters_clear.sql + fantasy_rosters_insert.sql (which use :named params);
-- clear runs once per distinct roster_id, then every insert, all in one transaction.
--
-- The pipeline sends rows already keyed by roster_id (= fantasy_team_info.user_team_id); teams missing from
-- fantasy_team_info are skipped there. Clear and insert every roster in the batch in one transaction so a
-- failure can't leave a team with an empty roster.

-- name: clear_roster
delete from fantasy_rosters where roster_id = ?;

-- name: insert_roster_player
-- Exactly one of player_id / def_id is set per row.
insert into fantasy_rosters (roster_id, player_id, def_id, is_starter) values (?, ?, ?, ?);
