#!/usr/bin/env python3
"""Bill subjects and advocacy scores: official topics for every voted bill, and named outside opinion on some votes.

What a bill is about comes from an official record: the Congressional Research Service files every bill under one
policy area (already in the bill table) and several legislative subjects (GPO bill status files). The app's sliders
and closeness use only that and the official roll calls.

Three advocacy groups publish, vote by vote, which side they wanted on roll calls of this Congress: the League of
Conservation Voters, Heritage Action and CPAC. Their scores are shown on a vote's page as context, each under its
publisher's name, and are never part of a slider or of closeness. This module writes two tables:

  bill_subject  the CRS legislative subjects of each voted bill, for topic search
  scored_vote   one publisher's score of one roll call: whether a yea was what it wanted, its reason and its page

A scored vote is kept only when its chamber, number and year match a roll call already in the database.
Usage: python3 data/positions.py [cache_dir] [civic.sqlite]   (adds the tables to an existing database)
"""
import html
import json
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch  # noqa: E402

SCHEMA = """
CREATE TABLE scored_vote (
  roll_id TEXT NOT NULL, publisher TEXT NOT NULL, short TEXT NOT NULL, yea_is_for INTEGER NOT NULL, title TEXT NOT NULL,
  reason TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY (roll_id, publisher)) WITHOUT ROWID;
CREATE TABLE bill_subject (bill_id TEXT NOT NULL, subject TEXT NOT NULL, PRIMARY KEY (bill_id, subject)) WITHOUT ROWID;
CREATE INDEX subject_bill ON bill_subject (subject);
"""

# publisher key -> (name, short name, site, scorecard url, what the row covers)
PUBLISHERS = {
    "lcv": ("league of conservation voters", "lcv", "lcv.org",
            "https://www.lcv.org/scorecard/", "national environmental scorecard: the side lcv calls pro-environment on each scored vote"),
    "heritage": ("heritage action", "heritage action", "heritageaction.com",
                 "https://heritageaction.com/scorecard/votes", "key votes: the side heritage action asked members to take"),
    "cpac": ("cpac", "cpac", "ratings.cpac.org",
             "https://ratings.cpac.org/", "congressional ratings: the side cpac calls the conservative position on each scored vote"),
}
LCV_API = "https://www.lcv.org/wp-json/wp/v2"
HERITAGE_API = "https://heritageaction.com/api/scorecard/votes?perPage=100&session={congress}"
CPAC_API = "https://ratings.cpac.org/api/apps/6a1762f455c4e8dd8e3b0424/entities/Bills?q={query}&limit=5000"
GAP = ("the league of conservation voters, heritage action and cpac scored {scored} of {rolls} roll calls. their scores are shown on those "
       "votes as each group's opinion and are not part of your sliders or of closeness.")
MONTHS = "January February March April May June July August September October November December".split()


def plain(markup):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup or ""))).strip()


def download():
    """Save each scorecard as published. Returns nothing; load() reads the cache."""
    def lcv_pages():
        page = 1
        while True:
            body = fetch.get(f"{LCV_API}/roll-call-vote?per_page=100&page={page}&_fields=id,date,link,lang,title,content",
                             f"scorecards/lcv/votes_{page:02d}.json", refresh=True)
            if not body or len(json.loads(body)) < 100:
                break
            page += 1

    def heritage_votes():
        for congress in fetch.congresses():
            fetch.get(HERITAGE_API.format(congress=congress), f"scorecards/heritage/votes_{congress}.json", refresh=True)

    def cpac_bills():
        for _, _, year in fetch.sessions():
            query = json.dumps({"bill_state": "US", "bill_year": year}, separators=(",", ":")).replace('"', "%22").replace("{", "%7B").replace("}", "%7D")
            fetch.get(CPAC_API.format(query=query), f"scorecards/cpac/bills_{year}.json", refresh=True)

    # These are advocacy groups' sites, not the record. One of them being down or changed must not stop the
    # official records from being published: its last saved copy, if any, is used.
    for group in (lcv_pages, heritage_votes, cpac_bills):
        try:
            group()
        except Exception as error:
            print("scorecard not refreshed:", group.__name__, error, flush=True)


def cached(path):
    full = os.path.join(fetch.CACHE, path)
    if not os.path.exists(full):
        return None
    with open(full, "rb") as handle:
        return json.loads(handle.read())


def lcv(rolls):
    """LCV's pages go back decades and name the chamber and roll number but not the Congress. A page is matched to a
    roll call only when all of these hold: a date in its text is the date of that numbered roll call, any year written
    after that date is the roll call's year, the page was published on or after the vote, and the tally it quotes
    ("by a vote of 50-49") is the official tally. Pages that quote no tally are left out."""
    by_date = {(r["chamber"], r["number"], r["date"][5:]): r for r in rolls.values()}
    page, seen = 1, set()
    while (posts := cached(f"scorecards/lcv/votes_{page:02d}.json")) is not None:
        page += 1
        for post in posts:
            body = plain(post["content"]["rendered"])
            number = re.search(r"(House|Senate) roll call vote (\d+)", body, re.I)
            wanted = re.search(r"\b(YES|NO) IS THE PRO-ENVIRONMENT VOTE", body)
            tally = re.search(r"vote of (\d+)\s*[-\u2013\u2014]\s*(\d+)", body)
            if post.get("lang") != "en" or not number or not wanted or not tally:
                continue
            roll = None
            for month, day, year in re.findall(rf"({'|'.join(MONTHS)}) (\d{{1,2}})(?:, (\d{{4}}))?", body):
                found = by_date.get((number.group(1)[0].upper(), int(number.group(2)), f"{MONTHS.index(month) + 1:02d}-{int(day):02d}"))
                if (found and (not year or int(year) == found["year"]) and post["date"][:10] >= found["date"]
                        and (int(tally.group(1)), int(tally.group(2))) == (found["yeas"], found["nays"])):
                    roll = found["id"]
                    break
            if not roll or roll in seen:
                continue
            seen.add(roll)
            reason = body[:body.rfind(wanted.group(0))].strip()
            yield "lcv", roll, wanted.group(1) == "YES", plain(post["title"]["rendered"]), reason, post["link"]


def heritage(rolls):
    for vote in [v for congress in fetch.congresses() for v in (cached(f"scorecards/heritage/votes_{congress}.json") or {}).get("data", [])]:
        match = re.fullmatch(r"([hs])(\d+)-(\d{4})", vote.get("roll_id") or "")
        roll = match and rolls.get(f"{match.group(1)}{match.group(3)}-{int(match.group(2))}")
        if not roll or vote.get("preferred_vote") not in ("yes", "no"):
            continue
        yield ("heritage", roll["id"], vote["preferred_vote"] == "yes",
               plain(vote["title"]), plain(vote.get("position_text") or vote.get("description")), vote["url"])


def cpac(rolls):
    for _, _, year in fetch.sessions():
        for bill in cached(f"scorecards/cpac/bills_{year}.json") or []:
            match = re.fullmatch(r"us([hs])(\d{4})rc(\d+)", bill.get("bill_id") or "")
            roll = match and rolls.get(f"{match.group(1)}{match.group(2)}-{int(match.group(3))}")
            if not roll or bill.get("conservative_position") not in ("S", "O"):
                continue
            yield ("cpac", roll["id"], bill["conservative_position"] == "S",
                   plain(bill["bill_name"]), plain(bill["bill_description"]), PUBLISHERS["cpac"][3])


def subjects(db):
    rows = []
    for bill_id, congress, kind, number in db.execute("SELECT id, congress, type, number FROM bill WHERE has_record = 1"):
        path = os.path.join(fetch.CACHE, f"bills/{congress}/{kind}{number}.xml")
        if not os.path.exists(path):
            continue
        names = {item.findtext("name", "").strip() for item in ET.parse(path).getroot().iter("legislativeSubjects") for item in item.iter("item")}
        rows += [(bill_id, name) for name in sorted(names) if name]
    return rows


def load(db, fetched):
    """Write the two tables into an open database that already has roll, vote, bill and source."""
    db.row_factory = sqlite3.Row
    rolls = {r["id"]: dict(r) for r in db.execute("SELECT id, lower(chamber) AS c, chamber, number, year, date, yeas, nays FROM roll")}
    by_key = {f"{r['c']}{r['year']}-{r['number']}": r for r in rolls.values()}
    # A publisher scores a roll call once.
    votes = {}
    for publisher, roll, yea, title, reason, url in list(lcv(rolls)) + list(heritage(by_key)) + list(cpac(by_key)):
        votes.setdefault((roll, publisher), (int(yea), title, reason, url))
    tagged = subjects(db)
    if not votes or not tagged:
        raise SystemExit("no scored vote or no bill subject was read; the database is left as it was")

    # Everything is read before anything is replaced, and the replacement is one transaction.
    db.commit()
    db.execute("BEGIN")
    for table in ("issue", "scored_vote", "bill_subject"):
        db.execute(f"DROP TABLE IF EXISTS {table}")
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)
    db.executemany("INSERT INTO scored_vote VALUES (?,?,?,?,?,?,?)", [
        (roll, PUBLISHERS[publisher][0], PUBLISHERS[publisher][1], yea, title, reason, url)
        for (roll, publisher), (yea, title, reason, url) in votes.items()])
    db.executemany("INSERT INTO bill_subject VALUES (?,?)", tagged)

    db.execute("DELETE FROM source WHERE id LIKE 'scorecard-%' OR id = 'crs-subjects'")
    position = db.execute("SELECT COALESCE(MAX(position), -1) FROM source").fetchone()[0]
    for key, (name, _, site, url, covers) in PUBLISHERS.items():
        count = sum(publisher == key for _, publisher in votes)
        position += 1
        db.execute("INSERT INTO source VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (f"scorecard-{key}", name, site, covers, url, "advocacy group", "positions", count, f"{count} scored roll calls", fetched, position))
    db.execute("INSERT INTO source VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               ("crs-subjects", "congressional research service", "govinfo.gov", "policy area and legislative subjects of each voted bill",
                "https://www.congress.gov/help/field-values/legislative-subject-terms", "official", "topics", len({b for b, _ in tagged}),
                f"{len(tagged)} subject tags on {len({b for b, _ in tagged})} bills", fetched, position + 1))
    db.commit()
    return {"scored_rolls": len({roll for roll, _ in votes}), "scores": len(votes), "bill_subjects": len(tagged)}


def main():
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "..", "Civic", "Resources", "civic.sqlite")
    db = sqlite3.connect(out)
    download()
    fetch.bills([(kind, number) for kind, number in db.execute("SELECT type, number FROM bill WHERE has_record = 1")])
    fetched = db.execute("SELECT value FROM meta WHERE key = 'fetched'").fetchone()[0]
    scored = load(db, fetched)
    db.execute("DELETE FROM gap WHERE text LIKE 'closeness compares%' OR text LIKE 'the league of conservation voters, heritage%'")
    db.execute("INSERT INTO gap SELECT COALESCE(MAX(position), -1) + 1, ? FROM gap",
               (GAP.format(scored=scored["scored_rolls"], rolls=db.execute("SELECT COUNT(*) FROM roll").fetchone()[0]),))
    db.commit()
    print(json.dumps(scored, indent=1))
    db.execute("VACUUM")
    db.close()


if __name__ == "__main__":
    main()
