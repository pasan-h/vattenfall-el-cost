"""Average spot prices from elprisetjustnu.se (Swedish areas, from November 2022)."""

import asyncio
from datetime import date, timedelta

from aiohttp import ClientSession, ClientTimeout

FIRST_DAY = date(2022, 11, 1)
URL = "https://www.elprisetjustnu.se/api/v1/prices/{:%Y/%m-%d}_{}.json"


class PriceClient:
    def __init__(self, session: ClientSession, area: str) -> None:
        self.session = session
        self.area = area
        self._days: dict[date, list[float]] = {}
        self._limit = asyncio.Semaphore(4)

    async def _async_day(self, day: date) -> list[float]:
        if day not in self._days:
            async with self._limit:
                async with self.session.get(
                    URL.format(day, self.area), timeout=ClientTimeout(total=30)
                ) as response:
                    response.raise_for_status()
                    rows = await response.json()
            self._days[day] = [row["SEK_per_kWh"] for row in rows]
        return self._days[day]

    async def async_average(self, first: date, last: date) -> float:
        """Plain average of every price between two days, per kWh excl. VAT."""
        days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        results = await asyncio.gather(*map(self._async_day, days))
        values = [value for result in results for value in result]
        return sum(values) / len(values)
