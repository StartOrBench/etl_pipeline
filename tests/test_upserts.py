import json
import python.db

UPSERT_TEAM = '''insert into fantasy_team_info (league_id, provider_team_id, tot_points, wins, losses, team_name, owner_name)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    on conflict (league_id, provider_team_id) do update set
                                  tot_points = excluded.tot_points,
                                  wins = excluded.wins,
                                  losses = excluded.losses,
                                  team_name = excluded.team_name,
                                  updated_at = now();'''


def test_sleeper_league_upsert():
    """A second upsert for the same (league_id, provider_team_id) updates the row instead of adding one."""
    conn = python.db.connect()
    with conn:
        # Everything below is rolled back, so the test leaves the database untouched
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                # Throwaway league so the fantasy_team_info foreign key is satisfied
                cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility,
                                                            join_policy, roster_size, num_teams, league_rules)
                                values (-1, 'test', 2026, 'upsert test', 'PRIVATE', 'OPEN', 15, 2, %s)
                                returning league_id''', (json.dumps({}),))
                league_id = cur.fetchone()[0]

                cur.execute(UPSERT_TEAM, (league_id, 1, 300, 3, 4, 'megaloser', 'owner'))
                cur.execute('select user_team_id from fantasy_team_info where league_id = %s', (league_id,))
                original_id = cur.fetchone()[0]

                cur.execute(UPSERT_TEAM, (league_id, 1, 400, 5, 2, 'megawinner', 'owner'))

                cur.execute('''select user_team_id, tot_points, wins, losses, team_name
                                from fantasy_team_info where league_id = %s''', (league_id,))
                rows = cur.fetchall()

    assert len(rows) == 1
    user_team_id, tot_points, wins, losses, team_name = rows[0]
    assert user_team_id == original_id
    assert (tot_points, wins, losses, team_name) == (400, 5, 2, 'megawinner')
