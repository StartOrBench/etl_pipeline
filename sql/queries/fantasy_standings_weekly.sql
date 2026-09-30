-- Weekly standings update for fantasy_team_info. Runs Tuesday mornings after the week's games are final.
-- Sent one row per team, keyed by our league_id and the provider's team id.
--
-- Never touches user_id: it isn't in the insert column list, so a new team starts unlinked and an
-- existing team keeps whoever linked it. Linking happens only through the league import.

-- name: upsert_standings
insert into fantasy_team_info (league_id, provider_team_id, tot_points, wins, losses, team_name, owner_name)
    values (?, ?, ?, ?, ?, ?, ?)
    on conflict (league_id, provider_team_id) do update set
        tot_points = excluded.tot_points,
        wins       = excluded.wins,
        losses     = excluded.losses,
        team_name  = excluded.team_name,
        owner_name = excluded.owner_name,
        updated_at = now();
