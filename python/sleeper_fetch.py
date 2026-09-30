import httpx
import logging

logger = logging.getLogger(__name__)


base_url = "https://api.sleeper.app/v1"
league_rosters_url = "/league/<league_id>/rosters"
user_team_url = "/league/<league_id>/users"
league_info_url = "/league/<league_id>"

def get_league(client: httpx.Client, league_id: str) -> tuple[list, list]:
    """
    Raw rosters and users responses for one league. Raises unless both succeed, so callers never pair
    one league's rosters with another league's users.
    :return: (rosters, users)
    """
    rosters_response = client.get(base_url + league_rosters_url.replace('<league_id>', str(league_id)), timeout=10)
    rosters_response.raise_for_status()
    users_response = client.get(base_url + user_team_url.replace('<league_id>', str(league_id)), timeout=10)
    users_response.raise_for_status()
    return rosters_response.json(), users_response.json()

def get_league_week(client: httpx.Client, league_id: str) -> int | None:
    """The league's current week (settings.leg), e.g. 4 during NFL week 4. None if Sleeper doesn't report one."""
    response = client.get(base_url + league_info_url.replace('<league_id>', str(league_id)), timeout=10)
    response.raise_for_status()
    return ((response.json() or {}).get('settings') or {}).get('leg')

