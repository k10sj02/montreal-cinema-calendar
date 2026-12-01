from datetime import date

from montreal_cinema_calendar.sources.cineplex import CineplexForumSource, CineplexQuartierLatinSource
from montreal_cinema_calendar.ics import render


class FakeFetcher:
    def __init__(self, payload):
        self.payload = payload
        self.request = None

    def get_json(self, url, *, headers=None):
        self.request = (url, headers)
        return self.payload


def test_forum_showtime_metadata_and_stable_session_id():
    fetcher = FakeFetcher([{
        "theatre": "Cinéma Cineplex Forum et VIP",
        "theatreId": 9109,
        "dates": [{
            "startDate": "2026-11-06T00:00:00",
            "movies": [{
                "id": 61767,
                "name": "Wicker",
                "runtimeInMinutes": 105,
                "localRating": "13ans+",
                "warnings": ["Sexual Content"],
                "language": "English",
                "detailPageUrl": "https://www.cineplex.com/movie/wicker",
                "experiences": [{
                    "experienceTypes": ["Recliner"],
                    "isCcEnabled": True,
                    "isDsEnabled": False,
                    "sessions": [{
                        "vistaSessionId": 123456,
                        "showStartDateTime": "2026-11-06T22:10:00",
                        "auditorium": "Cinema 4",
                        "ticketingUrl": "https://tickets.example/123456",
                    }],
                }],
            }],
        }],
    }])

    source = CineplexForumSource(fetcher)
    events = source.fetch([date(2026, 11, 6)])

    assert len(events) == 1
    event = events[0]
    assert event.title == "Wicker"
    assert event.source_id == "123456"
    assert event.start.isoformat() == "2026-11-06T22:10:00-05:00"
    assert event.runtime_minutes == 105
    assert event.language == "English"
    assert event.format == "Recliner, CC"
    assert event.room == "Cinema 4"
    assert "Rating: 13ans+" in event.description
    assert source.coverage_end == date(2026, 11, 6)
    assert fetcher.request[1]["Ocp-Apim-Subscription-Key"]


def test_forum_ignores_dates_outside_requested_window():
    fetcher = FakeFetcher([{
        "theatreId": 9109,
        "dates": [{"startDate": "2027-01-01T00:00:00", "movies": []}],
    }])
    source = CineplexForumSource(fetcher)
    assert source.fetch([date(2026, 11, 6)]) == []
    assert source.coverage_end == date(2027, 1, 1)


def test_quartier_latin_missing_films_reach_the_feed():
    day = date(2026, 11, 30)
    films = [
        ("Club Kid: Enfant de la nuit", [(600864, "19:15"), (600866, "22:10")]),
        ("Elsinore (version française)", [(600856, "18:55"), (600876, "22:15")]),
    ]
    movies = [{
        "name": title,
        "experiences": [{"sessions": [
            {"vistaSessionId": session, "showStartDateTime": f"{day}T{time}:00"}
            for session, time in sessions
        ]}],
    } for title, sessions in films]
    fetcher = FakeFetcher([{"theatreId": 9172, "dates": [
        {"startDate": str(day), "movies": movies},
    ]}])
    source = CineplexQuartierLatinSource(fetcher)
    feed = render(source.fetch([day]))
    assert fetcher.request[0].endswith("LocationId=9172")
    assert source.covered_days == {day}
    assert feed.count("BEGIN:VEVENT") == 4
    for time in ("1915", "2210", "1855", "2215"):
        assert f"DTSTART;TZID=America/Toronto:20261130T{time}00" in feed
