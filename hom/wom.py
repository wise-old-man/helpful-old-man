import asyncio
from datetime import datetime
from typing import Any
from typing import Dict
from typing import List
from typing import NamedTuple
from typing import Optional
from typing import Tuple
from typing import Union
from typing import cast
from urllib.parse import quote

import aiohttp

from hom.config import Config
from hom.config import Constants


def _creation_time(value: object) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


class CreatedApiKey(NamedTuple):
    key: str
    created_at: Optional[datetime]


class ApiKeyDetails(NamedTuple):
    application: str
    suffix: str
    active: bool
    created_at: Optional[datetime]

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "ApiKeyDetails":
        project = row.get("application")
        name = project if isinstance(project, str) and project else "Unknown project"
        return cls(name, row["keySuffix"], row["active"], _creation_time(row.get("createdAt")))


class DeveloperKeys(NamedTuple):
    usernames: List[str]
    keys: List[ApiKeyDetails]


class WomClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._base = Config.HOM_BASE_API_URL

    async def create_api_key(
        self, discord_id: int, discord_username: str, application: str
    ) -> Optional[CreatedApiKey]:
        try:
            async with self._session.post(
                f"{self._base}/developers/{discord_id}/api-keys",
                json={
                    "application": application,
                    "discordUsername": discord_username,
                    "adminPassword": Config.SHARED_ADMIN_PASSWORD,
                },
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=False,
            ) as response:
                if response.status != 201:
                    return None
                data = await response.json()
                if not isinstance(data, dict):
                    return None
                key = cast(Dict[str, Any], data).get("key")
                if not isinstance(key, str) or not key.strip():
                    return None
                details = cast(Dict[str, Any], data).get("details")
                created_at = (
                    cast(Dict[str, Any], details).get("createdAt")
                    if isinstance(details, dict)
                    else None
                )
                return CreatedApiKey(key, _creation_time(created_at))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def developer_api_keys(self, discord_id: str) -> Optional[DeveloperKeys]:
        """Keep distinct usernames in newest-first order, including revoked keys."""
        try:
            async with self._session.get(
                f"{self._base}/developers/{discord_id}/api-keys",
                headers={**Constants.HEADERS, "x-admin-password": Config.SHARED_ADMIN_PASSWORD},
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    return None
                data = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

        if not isinstance(data, list):
            return None
        usernames: Dict[str, None] = {}
        keys: List[ApiKeyDetails] = []
        for item in cast(List[object], data):
            if not isinstance(item, dict):
                return None
            row = cast(Dict[str, Any], item)
            if row.get("discordId") != discord_id or not isinstance(row.get("active"), bool):
                return None
            developer = row.get("developer")
            if isinstance(developer, str) and developer.strip():
                usernames[developer.strip()] = None
            suffix = row.get("keySuffix")
            if not isinstance(suffix, str) or len(suffix) != 4:
                return None
            keys.append(ApiKeyDetails.from_row(row))
        return DeveloperKeys(list(usernames), keys)

    async def revoke_api_key(self, discord_id: str, suffix: str) -> Optional[ApiKeyDetails]:
        """Return key details only after WOM confirms revocation."""
        try:
            async with self._session.delete(
                f"{self._base}/developers/{discord_id}/api-keys/{quote(suffix, safe='')}",
                json={"adminPassword": Config.SHARED_ADMIN_PASSWORD},
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    return None
                data = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

        if not isinstance(data, dict):
            return None
        row = cast(Dict[str, Any], data)
        if (
            row.get("discordId") == discord_id
            and row.get("keySuffix") == suffix
            and row.get("active") is False
        ):
            return ApiKeyDetails.from_row(row)
        return None

    async def link_developer_api_keys(
        self, developer: str, discord_user_id: int, created_at: Optional[str] = None
    ) -> Optional[int]:
        """Return the matching key count, zero for no match, or None on failure."""
        payload = {
            "adminPassword": Config.SHARED_ADMIN_PASSWORD,
            "developerDiscordId": str(discord_user_id),
        }
        if created_at is not None:
            payload["createdAt"] = created_at
        try:
            async with self._session.put(
                f"{self._base}/api-keys/developer/{quote(developer, safe='')}",
                json=payload,
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 404:
                    data = await response.json()
                    return (
                        0
                        if isinstance(data, dict)
                        and cast(Dict[str, Any], data).get("code") == "API_KEY_NOT_FOUND"
                        else None
                    )
                if response.status != 200:
                    return None
                data = await response.json()
                count = (
                    cast(Dict[str, Any], data).get("updatedCount")
                    if isinstance(data, dict)
                    else None
                )
                return count if type(count) is int and count >= 0 else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def get_group(self, group_id: Union[str, int]) -> Optional[Dict[str, Any]]:
        async with self._session.get(
            f"{self._base}/groups/{group_id}", headers=Constants.HEADERS
        ) as r:
            return await r.json() if r.status == 200 else None

    async def get_player_competitions(self, username: str) -> Optional[List[Dict[str, Any]]]:
        try:
            async with self._session.get(
                f"{self._base}/players/{username}/competitions",
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                return await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError):
            return None

    async def remove_competition_participant(
        self, competition_id: Union[str, int], rsn: str
    ) -> Tuple[int, str]:
        async with self._session.delete(
            f"{self._base}/competitions/{competition_id}/participants",
            json={"participants": [rsn], "adminPassword": Config.SHARED_ADMIN_PASSWORD},
            headers=Constants.HEADERS,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            return r.status, await r.text()

    async def verify_group(self, group_id: str) -> bool:
        async with self._session.put(
            f"{self._base}/groups/{group_id}/verify",
            json={"adminPassword": Config.SHARED_ADMIN_PASSWORD},
            headers=Constants.HEADERS,
        ) as r:
            return r.status == 200

    async def reset_group_code(self, group_id: Union[str, int]) -> Optional[Dict[str, Any]]:
        try:
            async with self._session.put(
                f"{self._base}/groups/{group_id}/reset-code",
                json={"adminPassword": Config.SHARED_ADMIN_PASSWORD},
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                return await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError):
            return None

    async def remove_player_group(
        self, rsn: str, group_id: Union[str, int]
    ) -> Optional[Dict[str, Any]]:
        try:
            async with self._session.delete(
                f"{self._base}/groups/{group_id}/members",
                json={"members": [rsn], "adminPassword": Config.SHARED_ADMIN_PASSWORD},
                headers=Constants.HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                return await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError):
            return None
