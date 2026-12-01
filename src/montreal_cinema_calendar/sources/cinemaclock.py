from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from html import unescape
import json
import re
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from ..models import Screening, TZID


class CinemaClockSource:
    """Citywide fallback for cinemas not covered by a direct venue source."""

    name = "cinemaclock-montreal"
    base_url = "https://www.cinemaclock.com"
    listing_url = f"{base_url}/montreal-qc/movie-theaters"

    def __init__(self, fetcher):
        self.fetcher = fetcher
        self.venue_coverage: dict[str, set[date]] = {}
        self.venue_errors: dict[str, str] = {}

    def fetch(self, days: list[date]) -> list[Screening]:
        listing = BeautifulSoup(self._get(self.listing_url), "html.parser")
        paths = sorted({
            link.get("href")
            for link in listing.select('a[href^="/movie-theaters/"]')
            if link.get("href")
        })
        if not paths:
            raise RuntimeError("CinemaClock Montréal cinema list contained no venues")

        wanted = {(value.month, value.day): value for value in days}
        self.venue_coverage.clear()
        self.venue_errors.clear()
        events: list[Screening] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            pages = {path: pool.submit(self._fetch_page, path) for path in paths}
            for path, page in pages.items():
                try:
                    _, html = page.result()
                    parsed, dates = self._parse_theatre(path, html, wanted)
                except (RuntimeError, ValueError) as exc:
                    self.venue_errors[path] = str(exc)
                    continue
                events.extend(parsed)
                if parsed:
                    self.venue_coverage.setdefault(parsed[0].venue, set()).update(dates)
        if not events and self.venue_errors:
            raise RuntimeError(f"No CinemaClock screenings parsed; {len(self.venue_errors)} venue errors")
        return events

    def _fetch_page(self, path: str) -> tuple[str, str]:
        url = f"{self.base_url}/montreal-qc{path}"
        return path, self._get(url)

    def _get(self, url: str) -> str:
        return self.fetcher.get(url, headers={"Accept-Language": "en-CA,en;q=0.9"})

    def _parse_theatre(
        self, path: str, html: str, wanted: dict[tuple[int, int], date]
    ) -> tuple[list[Screening], list[date]]:
        soup = BeautifulSoup(html, "html.parser")
        theatre = _theatre_details(soup) or _theatre_details_raw(html)
        if not theatre:
            raise RuntimeError(f"CinemaClock venue page lacked theatre metadata: {path}")
        venue, address = theatre
        page_url = f"{self.base_url}/montreal-qc{path}"
        events: list[Screening] = []
        covered_dates: list[date] = []

        for block in soup.select("div.showtimeblock.movie"):
            title_link = block.select_one("h3.movietitle a")
            if not title_link:
                raise ValueError("CinemaClock movie block has no title link")
            title = unescape(title_link.get_text(" ", strip=True))
            movie_url = urljoin(self.base_url, title_link.get("href", page_url))
            runtime = _runtime(block)
            rating = block.select_one(".moviegenre .rtQC")
            language = _language(block)
            movie_description = f"Québec rating: {rating.get_text(' ', strip=True)}" if rating else ""

            for presentation in block.select("div.filall"):
                format_label = _format(presentation)
                for paragraph in presentation.select("p.times, p.timesother"):
                    date_labels = paragraph.select("u")
                    if not date_labels and paragraph.select(".tix"):
                        raise ValueError("CinemaClock showtimes have no date label")
                    for date_label in date_labels:
                        match = re.search(
                            r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})",
                            date_label.get_text(" ", strip=True),
                        )
                        if not match:
                            raise ValueError("CinemaClock showtime has an unrecognized date label")
                        event_date = wanted.get((_MONTHS[match.group(1)], int(match.group(2))))
                        if not event_date:
                            continue
                        times = date_label.find_next_sibling("i")
                        showtimes = times.select("span.tix") if times else []
                        if not showtimes:
                            raise ValueError("CinemaClock date has no recognizable showtimes")
                        covered_dates.append(event_date)
                        for showtime in showtimes:
                            raw_time = showtime.get("data-time", "").zfill(4)
                            if not showtime.get("data-time") or not raw_time.isdigit() or len(raw_time) != 4:
                                raise ValueError("CinemaClock showtime has an invalid start time")
                            start = datetime(
                                event_date.year, event_date.month, event_date.day,
                                int(raw_time[:2]), int(raw_time[2:]), tzinfo=ZoneInfo(TZID),
                            )
                            source_id = showtime.get("id")
                            if not source_id:
                                raise ValueError("CinemaClock showtime has no session ID")
                            events.append(Screening(
                                source=self.name, source_id=source_id, title=title, start=start,
                                venue=venue, address=address, url=movie_url,
                                description=movie_description, runtime_minutes=runtime,
                                language=language, format=format_label,
                            ))
        return events, covered_dates


def _theatre_details(soup: BeautifulSoup) -> tuple[str, str] | None:
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(script.string or script.get_text())
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and value.get("@type") == "MovieTheater":
            address = value.get("address") or {}
            parts = [address.get("streetAddress"), address.get("addressLocality"),
                     address.get("addressRegion"), address.get("postalCode")]
            return unescape(value.get("name", "")), ", ".join(str(part) for part in parts if part)
    title = soup.select_one("#h1title h1")
    address = soup.select_one("#h1address")
    if title and address:
        address_text = address.get_text(" ", strip=True).replace("...", "")
        address_text = re.sub(r"\s+", " ", address_text).strip(" ,·")
        return unescape(title.get_text(" ", strip=True)), unescape(address_text)
    return None


def _theatre_details_raw(html: str) -> tuple[str, str] | None:
    title = re.search(r'<div id="h1title".*?<h1>(.*?)</h1>', html, re.DOTALL)
    address = re.search(r'<div id="h1address"[^>]*>(.*?)<svg', html, re.DOTALL)
    if not title or not address:
        return None
    title_text = BeautifulSoup(title.group(1), "html.parser").get_text(" ", strip=True)
    address_text = BeautifulSoup(address.group(1), "html.parser").get_text(" ", strip=True)
    address_text = re.sub(r"\s+", " ", address_text).replace("...", "").strip(" ,·")
    return unescape(title_text), unescape(address_text)


def _runtime(block) -> int | None:
    genre = block.select_one(".moviegenre")
    match = re.search(r"(?:(\d+)h)?(\d+)m", genre.get_text(" ", strip=True) if genre else "")
    return (int(match.group(1) or 0) * 60 + int(match.group(2))) if match else None


def _language(block) -> str:
    value = block.select_one(".movietitleother .subt")
    if not value:
        return ""
    return re.sub(r"^(?:in|version of)\s+", "", value.get_text(" ", strip=True), flags=re.IGNORECASE)


def _format(presentation) -> str:
    values = [node.get_text(" ", strip=True) for node in presentation.select("p.timesalso")]
    return " · ".join(value for value in values if value)


_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}
