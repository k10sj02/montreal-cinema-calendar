from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from icalendar import Calendar

from montreal_cinema_calendar.calendar import merge, reconcile
from montreal_cinema_calendar.ics import render
from montreal_cinema_calendar.models import Screening, TZID
from montreal_cinema_calendar.sources.cinemacinema import CinemaCinemaSource
from montreal_cinema_calendar.sources.cinema_politica import CinemaPoliticaSource
from montreal_cinema_calendar.sources.cinema_public import CinemaPublicSource
from montreal_cinema_calendar.sources.cinematheque import CinemathequeSource
from montreal_cinema_calendar.sources.microcinema import MicrocinemaSource


class FakeFetcher:
    def __init__(self, pages): self.pages = pages
    def get(self, url):
        for key, value in self.pages.items():
            if key in url: return value
        raise KeyError(url)


def sample(source="x", source_id="42"):
    return Screening(source, source_id, "Montréal, ma belle", datetime(2026,10,21,18,30,tzinfo=ZoneInfo(TZID)), "Venue", "1 rue Test, Montréal, QC", "https://example.test/e", runtime_minutes=90)


def test_valid_ics_timezone_utf8_and_duration():
    raw = render([sample()], datetime(2026,10,10,tzinfo=ZoneInfo("UTC")))
    parsed = Calendar.from_ical(raw)
    event = parsed.walk("VEVENT")[0]
    assert event["UID"] == sample().uid
    assert event.decoded("DTSTART").tzinfo.key == TZID
    assert event.decoded("DTEND").hour == 20
    assert max(len(line.encode()) for line in raw.splitlines()) <= 75


def test_uid_stable_across_title_and_time_correction():
    original = sample()
    corrected = Screening(**{**original.__dict__, "title":"Corrected", "start":original.start.replace(hour=19)})
    assert original.uid == corrected.uid


def test_merge_and_cancellation_only_after_successful_refresh():
    old = sample("venue", "gone")
    assert reconcile([], {old.uid:old}, set(), date(2026,10,10))[0].status == "CONFIRMED"
    assert reconcile([], {old.uid:old}, {"venue"}, date(2026,10,10))[0].status == "CANCELLED"
    assert len(merge([old, old])) == 1


def test_merge_prefers_direct_source_over_cinemaclock_copy():
    direct = sample("direct", "1")
    clock = replace(direct, source="cinemaclock-montreal", source_id="clock-1")
    assert merge([clock, direct]) == [direct]


def test_partial_source_only_cancels_dates_in_coverage():
    visible = sample("venue", "visible")
    later = Screening(**{**sample("venue", "later").__dict__, "start": datetime(2026,11,1,18,30,tzinfo=ZoneInfo(TZID))})
    got = reconcile([], {visible.uid: visible, later.uid: later}, {"venue"}, date(2026,10,10), {"venue": date(2026,10,25)})
    by_id = {item.source_id: item for item in got}
    assert by_id["visible"].status == "CANCELLED"
    assert by_id["later"].status == "CONFIRMED"


def test_cinemaclock_cancellation_requires_verified_venue_and_date():
    old = sample("cinemaclock-montreal", "old")
    previous = {old.uid: old}
    day = old.start.date()
    other_venue = {old.source: {"Another venue": {day}}}
    assert reconcile([], previous, {old.source}, day, venue_coverage=other_venue) == [old]

    covered_venue = {old.source: {old.venue: {day}}}
    cancelled, = reconcile([], previous, {old.source}, day, venue_coverage=covered_venue)
    assert cancelled.status == "CANCELLED"
    assert reconcile([], {old.uid: cancelled}, {old.source}, day, venue_coverage=covered_venue) == [cancelled]


def test_partial_source_cancels_legacy_cinematheque_entries_outside_coverage():
    legacy = Screening(**{**sample("cinematheque-quebecoise", "cinematheque|20261101T1830").__dict__, "start": datetime(2026,11,1,18,30,tzinfo=ZoneInfo(TZID))})
    got = reconcile([], {legacy.uid: legacy}, {"cinematheque-quebecoise"}, date(2026,10,10), {"cinematheque-quebecoise": date(2026,10,15)})
    assert got[0].status == "CANCELLED"


def test_cinematheque_cinoche_nuxt_payload():
    payload = '[["ShallowReactive",1],{"data":2},["ShallowReactive",3],{"theater-cinematheque-quebecoise":4},{"screenings":5},{"2026-10-14":6},[7],{"movies":8,"screening_groups":15},[9],{"id":10,"original_title":11,"slug":12,"running_time":13,"general_synopsis":14},43735,"6 portraits néoréalistes","6-portraits-neorealistes","01:16:00","<p>Synopsis</p>",[16],{"movie_id":10,"screenings":17,"type":19},[18],"14:15:00",{"name":20},"Version originale en français"]'
    page = f'<script id="__NUXT_DATA__" type="application/json">{payload}</script>'
    got = CinemathequeSource(FakeFetcher({"cinoche.com": page})).fetch([date(2026,10,14)])
    assert len(got) == 1
    assert got[0].title == "6 portraits néoréalistes"
    assert got[0].start.hour == 14 and got[0].start.minute == 15
    assert got[0].runtime_minutes == 76


def test_cinematheque_official_programme_pages():
    first = """La zone d'essai

[lundi 19 octobre 2026 à 21:00](https://omniwebticketing.com/cinematheque/?schdate=2026-10-19&perfix=14409)

[2](https://www.cinematheque.qc.ca/fr/programme/?page=2)"""
    second = """Flow

[mardi 20 octobre 2026 à 17:00](https://omniwebticketing.com/cinematheque/?schdate=2026-10-20&perfix=14391)"""
    source = CinemathequeSource(FakeFetcher({"?page=2": second, "r.jina.ai": first}))
    got = source._fetch_official([date(2026,10,19), date(2026,10,20)])
    assert [(event.title, event.start.hour) for event in got] == [("La zone d'essai", 21), ("Flow", 17)]
    assert got[0].source_id == "official:14409:20261019T2100"
    assert source.coverage_end == date(2026,10,20)


def test_cinemacinema_embedded_records():
    # Field shape captured from the official Svelte hydration payload.
    page = '''film_id:2190,cinema_id:1,titre:"NITASSINAN",genre1:"Documentaire",duree:78,representations:[{cinema_id:1,representation_id:52620,film_id:2190,titre:"NITASSINAN",representation_date:"2026-10-10T00:00:00.000Z",version:"VOSTF",heure_debut:"14 h 30",format:"2D",salle:4,salle_desc:""}]'''
    got = CinemaCinemaSource(FakeFetcher({"cinemacinema":page})).fetch([date(2026,10,10)])
    assert [(e.source_id,e.venue,e.start.hour,e.runtime_minutes) for e in got] == [("52620","Cinéma Beaubien",14,78)]


def test_cinema_politica_individual_detail():
    listing = '<a href="/screening/film-name/">Mon., Oct. 19</a>'
    detail = '<article id="post-58203"><h1>STEAL THIS STORY, PLEASE! – with guests</h1><h4>Monday, Oct. 19, 7:00pm</h4></article>'
    got = CinemaPoliticaSource(FakeFetcher({"local/concordia":listing,"screening/film-name":detail})).fetch([date(2026,10,19)])
    assert got[0].start.hour == 19
    assert got[0].admission == "BY DONATION"
    assert got[0].source_id == "58203"


def test_cinema_public_structured_schedule():
    payload = {"@context":"https://schema.org","@graph":{
        "0":{"@type":"MovieTheater","@id":"#casa","name":"Cinéma Public — Casa d’Italia","address":{"streetAddress":"505 rue Jean-Talon E","addressLocality":"Montréal","postalCode":"H2R 1T6"}},
        "@type":"ItemList","itemListElement":[{"item":{"@type":["Event","ScreeningEvent"],"@id":"https://cinemapublic.ca/seances/mirror-2026-10-18-1300#event","url":"https://cinemapublic.ca/seances/mirror-2026-10-18-1300","startDate":"2026-10-18T13:00:00-04:00","location":{"@id":"#casa"},"workPresented":{"name":"Mirror","inLanguage":"fr","director":{"name":"Andreï Tarkovski"}},"offers":{"url":"https://tickets.test/94689"}}}]}}
    page = f'<script type="application/ld+json">{__import__("json").dumps(payload)}</script>'
    got = CinemaPublicSource(FakeFetcher({"horaire": page})).fetch([date(2026,10,18)])
    assert [(e.title, e.start.hour, e.source_id) for e in got] == [("Mirror", 13, "mirror-2026-10-18-1300")]
    assert got[0].address == "505 rue Jean-Talon E, Montréal, H2R 1T6"


def test_microcinema_keeps_named_sources_and_avoids_core_duplicates():
    payload = {"nextOffset":None,"items":[
        {"id":"modern-1","title":"Small film","category":"film","status":"scheduled","startsAt":"2026-10-11T23:00:00Z","venue":{"slug":"cinema-moderne","name":"Cinéma Moderne"},"ticketUrl":"https://tickets.test/1","sources":["Cinéma Moderne horaire"],"tags":[]},
        {"id":"festival-1","title":"Opening film","category":"film","status":"scheduled","startsAt":"2026-10-12T00:00:00Z","venue":{"slug":"other","name":"Other"},"url":"https://events.test/1","sources":["RIDM"],"tags":[{"kind":"price","label":"Free"}]},
        {"id":"duplicate-1","title":"Core film","category":"film","status":"scheduled","startsAt":"2026-10-12T01:00:00Z","venue":{"slug":"cinema-beaubien","name":"Cinéma Beaubien"},"url":"https://events.test/2","sources":[],"tags":[]}]}
    got = MicrocinemaSource(FakeFetcher({"api/events": __import__("json").dumps(payload)})).fetch([date(2026,10,11)])
    assert [e.source_id for e in got] == ["modern-1", "festival-1"]
    assert got[1].admission == "FREE"
