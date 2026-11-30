#!/usr/bin/env python3
"""Build Civic/Resources/civic.sqlite from the raw cache that data/fetch.py downloads.

A plain SQLite file: members, roll calls, each member's vote, the bills behind the votes, FEC money and
certified election results. Every row keeps the URL of the official record it was read from.
Usage: python3 data/build.py [cache_dir] [output.sqlite]
"""
import datetime
import html
import json
import os
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import elections  # noqa: E402
import fetch  # noqa: E402
import positions  # noqa: E402

CACHE = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/civic-data/raw")
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "..", "Civic", "Resources", "civic.sqlite")
# The shape of the tables. An app reads only a database of the format it was built for; raise this, and
# `Database.format` in the app, whenever a table or column changes in a way an older app would misread.
FORMAT = 1


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def earlier(congress):
    """" (119th)" after the number of a bill or nomination of a Congress that has ended: the next one starts again from 1."""
    return "" if congress == fetch.seated() else f" ({ordinal(congress)})"


def bill_id(congress, kind, number):
    """"hr1" in the Congress the first records were built from, "120-hr1" after it: the same number is a new bill each Congress."""
    return f"{kind}{number}" if congress == fetch.FIRST else f"{congress}-{kind}{number}"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE source (
  id TEXT PRIMARY KEY, publisher TEXT NOT NULL, site TEXT NOT NULL, covers TEXT NOT NULL, url TEXT NOT NULL,
  kind TEXT NOT NULL, facts TEXT NOT NULL, records INTEGER NOT NULL, detail TEXT NOT NULL, fetched TEXT NOT NULL, position INTEGER NOT NULL);
CREATE TABLE member (
  id TEXT PRIMARY KEY, current INTEGER NOT NULL, chamber TEXT NOT NULL, name TEXT NOT NULL, first TEXT NOT NULL, last TEXT NOT NULL,
  party TEXT NOT NULL, caucus TEXT NOT NULL, state TEXT NOT NULL, state_name TEXT NOT NULL, district INTEGER, seat TEXT NOT NULL,
  voting INTEGER NOT NULL, birthday TEXT NOT NULL, since TEXT NOT NULL, term_start TEXT NOT NULL, term_end TEXT NOT NULL,
  senate_class INTEGER, lis TEXT NOT NULL, phone TEXT NOT NULL, office TEXT NOT NULL, url TEXT NOT NULL, hometown TEXT NOT NULL,
  photo INTEGER NOT NULL DEFAULT 0, election_id TEXT, search TEXT NOT NULL, source_url TEXT NOT NULL,
  with_party INTEGER NOT NULL DEFAULT 0, against_party INTEGER NOT NULL DEFAULT 0, missed INTEGER NOT NULL DEFAULT 0,
  eligible INTEGER NOT NULL DEFAULT 0, split_with INTEGER NOT NULL DEFAULT 0, split_counted INTEGER NOT NULL DEFAULT 0,
  monthly TEXT NOT NULL DEFAULT '[]', series TEXT NOT NULL DEFAULT '[]');
CREATE TABLE portrait (member_id TEXT PRIMARY KEY, small BLOB NOT NULL, large BLOB) WITHOUT ROWID;
CREATE TABLE committee_seat (member_id TEXT NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL, position INTEGER NOT NULL);
CREATE INDEX committee_member ON committee_seat (member_id);
CREATE TABLE roll (
  id TEXT PRIMARY KEY, chamber TEXT NOT NULL, year INTEGER NOT NULL, number INTEGER NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL,
  question TEXT NOT NULL, required TEXT NOT NULL, result TEXT NOT NULL, title TEXT NOT NULL, subject TEXT NOT NULL, bill_id TEXT,
  kind TEXT NOT NULL, yeas INTEGER NOT NULL, nays INTEGER NOT NULL, present INTEGER NOT NULL, not_voting INTEGER NOT NULL,
  d_yea INTEGER NOT NULL, d_nay INTEGER NOT NULL, r_yea INTEGER NOT NULL, r_nay INTEGER NOT NULL, i_yea INTEGER NOT NULL, i_nay INTEGER NOT NULL,
  split INTEGER NOT NULL, url TEXT NOT NULL, source_url TEXT NOT NULL, search TEXT NOT NULL, congress INTEGER NOT NULL DEFAULT 119);
CREATE INDEX roll_bill ON roll (bill_id);
CREATE INDEX roll_date ON roll (date DESC, time DESC);
CREATE TABLE vote (roll_id TEXT NOT NULL, member_id TEXT NOT NULL, cast TEXT NOT NULL, line INTEGER, party TEXT NOT NULL, PRIMARY KEY (member_id, roll_id)) WITHOUT ROWID;
CREATE INDEX vote_roll ON vote (roll_id);
CREATE TABLE bill (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, number INTEGER NOT NULL, label TEXT NOT NULL, title TEXT NOT NULL, short TEXT NOT NULL,
  sponsor_id TEXT NOT NULL, sponsor TEXT NOT NULL, sponsor_party TEXT NOT NULL, sponsor_state TEXT NOT NULL, introduced TEXT NOT NULL,
  policy TEXT NOT NULL, latest_date TEXT NOT NULL, latest_text TEXT NOT NULL, summary TEXT NOT NULL, cosponsors INTEGER NOT NULL,
  actions INTEGER NOT NULL, house_passed TEXT NOT NULL, senate_passed TEXT NOT NULL, presented TEXT NOT NULL, law TEXT NOT NULL,
  vetoed TEXT NOT NULL, has_record INTEGER NOT NULL, url TEXT NOT NULL, source_url TEXT NOT NULL, search TEXT NOT NULL,
  failed TEXT NOT NULL DEFAULT '', failed_in TEXT NOT NULL DEFAULT '', differences TEXT NOT NULL DEFAULT '', amendment INTEGER NOT NULL DEFAULT 0,
  tabled INTEGER NOT NULL DEFAULT 0, rewritten TEXT NOT NULL DEFAULT '',
  was TEXT NOT NULL DEFAULT '', summary_was TEXT NOT NULL DEFAULT '', congress INTEGER NOT NULL DEFAULT 119);
CREATE TABLE bill_action (bill_id TEXT NOT NULL, position INTEGER NOT NULL, date TEXT NOT NULL, text TEXT NOT NULL, origin TEXT NOT NULL, PRIMARY KEY (bill_id, position)) WITHOUT ROWID;
CREATE TABLE cosponsor (bill_id TEXT NOT NULL, position INTEGER NOT NULL, member_id TEXT NOT NULL, name TEXT NOT NULL, party TEXT NOT NULL,
  seat TEXT NOT NULL, date TEXT NOT NULL, original INTEGER NOT NULL, PRIMARY KEY (bill_id, position)) WITHOUT ROWID;
CREATE TABLE money (
  member_id TEXT NOT NULL, cycle INTEGER NOT NULL, fec_id TEXT NOT NULL, filed_as TEXT NOT NULL, office TEXT NOT NULL,
  receipts REAL NOT NULL, disbursements REAL NOT NULL, cash REAL NOT NULL, debts REAL NOT NULL, individuals REAL NOT NULL,
  committees REAL NOT NULL, party_committees REAL NOT NULL, candidate REAL NOT NULL, coverage_end TEXT NOT NULL, url TEXT NOT NULL,
  PRIMARY KEY (member_id, cycle, fec_id)) WITHOUT ROWID;
CREATE TABLE election (
  id TEXT PRIMARY KEY, year INTEGER NOT NULL, date TEXT NOT NULL, state TEXT NOT NULL, office TEXT NOT NULL, district INTEGER NOT NULL,
  special INTEGER NOT NULL, total INTEGER NOT NULL, page INTEGER NOT NULL, url TEXT NOT NULL, round TEXT NOT NULL);
CREATE TABLE candidate (election_id TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL, party TEXT NOT NULL, votes INTEGER NOT NULL,
  member_id TEXT, PRIMARY KEY (election_id, position)) WITHOUT ROWID;
CREATE TABLE zip (zip TEXT NOT NULL, state TEXT NOT NULL, district INTEGER NOT NULL, share REAL NOT NULL, PRIMARY KEY (zip, state, district)) WITHOUT ROWID;
CREATE TABLE gap (position INTEGER PRIMARY KEY, text TEXT NOT NULL);
"""

STATE_NAMES = {code: name.title().replace(" Of ", " of ") for name, code in elections.STATES.items() if "COMMONWEALTH" not in name}
PARTY = {"D": "Democrat", "R": "Republican", "I": "Independent", "ID": "Independent"}
MONTHS = {m: i + 1 for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}
BILL_TYPES = {"H R": "hr", "H RES": "hres", "H J RES": "hjres", "H CON RES": "hconres", "S": "s", "S RES": "sres",
              "S J RES": "sjres", "S CON RES": "sconres", "H.R.": "hr", "H.Res.": "hres", "H.J.Res.": "hjres",
              "H.Con.Res.": "hconres", "S.": "s", "S.Res.": "sres", "S.J.Res.": "sjres", "S.Con.Res.": "sconres"}
LABELS = {"hr": "H.R.", "hres": "H.Res.", "hjres": "H.J.Res.", "hconres": "H.Con.Res.", "s": "S.", "sres": "S.Res.",
          "sjres": "S.J.Res.", "sconres": "S.Con.Res."}
SLUGS = {"hr": "house-bill", "hres": "house-resolution", "hjres": "house-joint-resolution", "hconres": "house-concurrent-resolution",
         "s": "senate-bill", "sres": "senate-resolution", "sjres": "senate-joint-resolution", "sconres": "senate-concurrent-resolution"}


def read(path):
    with open(os.path.join(CACHE, path), "rb") as handle:
        return handle.read()


def key(*parts):
    text = unicodedata.normalize("NFKD", " ".join(p for p in parts if p)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", text)


def words(*parts):
    """Lower-case, accent-free text with single spaces, for LIKE searches."""
    text = unicodedata.normalize("NFKD", " ".join(p for p in parts if p)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def text(node, path, default=""):
    found = node.find(path) if node is not None else None
    # The Senate's files escape some characters twice ("Medicare &#38; Medicaid"), so undo what the parser left.
    return html.unescape(found.text).strip() if found is not None and found.text else default


HEADING = re.compile(r"^([A-Z][A-Z ]{3,}[A-Z]) - ")


def plain(line):
    """An action as plain text. The Library of Congress writes links into some lines as HTML, and the House floor
    record opens some with a heading in capitals ("POSTPONED PROCEEDINGS - ..."), which is set in sentence case."""
    line = re.sub(r"\s+", " ", re.sub(r"</?[A-Za-z][^>]*>", "", line)).strip()
    return HEADING.sub(lambda m: m.group(1).capitalize() + " - ", line)


def seat_label(chamber, state, district, voting=True):
    if chamber == "S":
        return f"{state} senator"
    if not voting:
        return f"{state} resident commissioner" if state == "PR" else f"{state} delegate"
    return f"{state}-{district}" if district else f"{state} at large"


# ---------------------------------------------------------------- members

def load_members(db):
    community = {p["id"]["bioguide"]: p for p in json.loads(read("members/legislators-current.json"))}
    historical = {}
    if os.path.exists(os.path.join(CACHE, "members/legislators-historical.json")):
        historical = {p["id"]["bioguide"]: p for p in json.loads(read("members/legislators-historical.json"))}
    members, seats = {}, []

    house = ET.fromstring(read("members/house_MemberData.xml"))
    committees = {}
    for committee in house.iter("committee"):
        if committee.get("comcode"):
            committees[committee.get("comcode")] = text(committee, "committee-fullname")
            for sub in committee.iter("subcommittee"):
                committees[sub.get("subcomcode")] = text(sub, "subcommittee-fullname")
    minority = text(house, "title-info/minority")
    vacancies = []
    for node in house.find("members"):
        info = node.find("member-info")
        bioguide = text(info, "bioguideID")
        code = text(node, "statedistrict")
        # The Clerk files American Samoa under AQ; its postal code, used by the FEC and election reports, is AS.
        state, number = {"AQ": "AS"}.get(code[:2], code[:2]), int(code[2:])
        if not bioguide:
            vacancies.append(code)
            continue
        label = text(info, "district")
        voting = label not in ("Delegate", "Resident Commissioner")
        record = community.get(bioguide, {})
        term = (record.get("terms") or [{}])[-1]
        first = text(info, "firstname")
        last = text(info, "lastname")
        suffix = text(info, "suffix")
        name = text(info, "official-name") or f"{first} {last}"
        sworn = info.find("sworn-date").get("date", "") if info.find("sworn-date") is not None else ""
        office = f"{text(info, 'office-room')} {text(info, 'office-building')}".strip()
        members[bioguide] = dict(
            id=bioguide, current=1, chamber="H", name=name, first=first, last=last + (f" {suffix}" if suffix else ""),
            party=PARTY.get(text(info, "party"), text(info, "party")), caucus=text(info, "caucus") or text(info, "party"),
            state=state, state_name=text(info, "state/state-fullname"), district=number, seat=seat_label("H", state, number, voting),
            voting=int(voting), birthday=record.get("bio", {}).get("birthday", ""),
            since=(record.get("terms") or [{}])[0].get("start", "") or iso(sworn), term_start=term.get("start", iso(sworn)),
            term_end=term.get("end", ""), senate_class=None, lis="", phone=text(info, "phone"), office=office,
            url=term.get("url", ""), hometown=text(info, "townname"), source_url="https://clerk.house.gov/xml/lists/MemberData.xml",
            fec=record.get("id", {}).get("fec", []))
        position = 0
        for group in node.iter("committee-assignments"):
            for seat in group:
                code_ = seat.get("comcode") or seat.get("subcomcode")
                if not code_ or code_ not in committees:
                    continue
                role = seat.get("leadership") or ("subcommittee" if seat.tag == "subcommittee" else "")
                if seat.tag == "committee":
                    # The Clerk marks chairs; the minority's first-ranked member of a committee is its ranking member.
                    if not role and seat.get("rank") == "1" and (text(info, "caucus") or text(info, "party")) == minority:
                        role = "Ranking Member"
                    seats.append((bioguide, code_, committees[code_], role or "member", position))
                    position += 1

    senate = ET.fromstring(read("members/cvc_member_data.xml"))
    # Each Senate committee's own roster says who chairs it and who is its ranking member or vice chairman.
    senate_roles = {}
    for code_ in sorted({c.get("code", "") for c in senate.iter("committee")}):
        path = f"members/senate_committees/{code_[:4]}.xml"
        if not os.path.exists(os.path.join(CACHE, path)):
            continue
        # Only the full committee's list: the file also carries each subcommittee's own chairman and ranking member.
        for seat in ET.fromstring(read(path)).findall("committees/members/member"):
            role = text(seat, "position")
            if role and role != "Member":
                senate_roles[(code_, key(text(seat, "name/last"), text(seat, "state")))] = {"Ranking": "Ranking Member"}.get(role, role)
    for node in senate.iter("senator"):
        bioguide = text(node, "bioguideId")
        record = community.get(bioguide, {})
        term = (record.get("terms") or [{}])[-1]
        first, last = text(node, "name/first"), text(node, "name/last")
        suffix = text(node, "name/suffix")
        state = text(node, "state")
        official = record.get("name", {}).get("official_full") or f"{first} {last}"
        members[bioguide] = dict(
            id=bioguide, current=1, chamber="S", name=official, first=first, last=last + (f" {suffix}" if suffix else ""),
            party=PARTY.get(text(node, "party"), text(node, "party")),
            caucus={"Democrat": "D", "Republican": "R"}.get(term.get("caucus", ""), text(node, "party")),
            state=state, state_name=STATE_NAMES.get(state, state), district=None, seat=seat_label("S", state, None), voting=1,
            birthday=record.get("bio", {}).get("birthday", ""), since=(record.get("terms") or [{}])[0].get("start", ""),
            term_start=term.get("start", ""), term_end=term.get("end", ""), senate_class=term.get("class"),
            lis=node.get("lis_member_id", ""), phone=term.get("phone", ""), office=text(node, "office") + " Senate Office Building",
            url=term.get("url", ""), hometown=text(node, "homeTown"),
            source_url="https://www.senate.gov/legislative/LIS_MEMBER/cvc_member_data.xml", fec=record.get("id", {}).get("fec", []))
        # The member file lists a senator's committees in no fixed order; the Senate's own order is by name.
        listed = sorted(node.iter("committee"), key=lambda c: (re.sub(r"^.*?Committee on (the )?", "", (c.text or "").strip()), c.get("code", "")))
        for position, committee in enumerate(listed):
            code_ = committee.get("code", "")
            seats.append((bioguide, code_, (committee.text or "").strip(), senate_roles.get((code_, key(last, state)), "member"), position))

    for member in members.values():
        member["caucus"] = member["caucus"][:1] or member["party"][:1]
    db.executemany("INSERT INTO committee_seat VALUES (?,?,?,?,?)", seats)
    return members, vacancies, community, historical


def iso(compact):
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}" if len(compact) == 8 else compact


def former(members, bioguide, chamber, party, state, last, first, historical, community):
    """Someone who voted this Congress and no longer holds the seat."""
    record = historical.get(bioguide) or community.get(bioguide) or {}
    names = record.get("name", {})
    name = names.get("official_full") or " ".join(p for p in [names.get("first") or first, names.get("last") or last] if p)
    terms = record.get("terms") or [{}]
    district = terms[-1].get("district") if chamber == "H" else None
    members[bioguide] = dict(
        id=bioguide, current=0, chamber=chamber, name=name or last, first=names.get("first") or first, last=names.get("last") or last,
        party=PARTY.get(party, party), caucus=party[:1], state=state, state_name=STATE_NAMES.get(state, state), district=district,
        seat="former " + ("senator" if chamber == "S" else "representative") + f" · {state}", voting=1,
        birthday=record.get("bio", {}).get("birthday", ""), since=terms[0].get("start", ""), term_start=terms[-1].get("start", ""),
        term_end=terms[-1].get("end", ""), senate_class=None, lis="", phone="", office="", url="", hometown="",
        source_url="https://clerk.house.gov/Votes" if chamber == "H" else "https://www.senate.gov/legislative/votes_new.htm", fec=[])


# ---------------------------------------------------------------- roll calls

def bill_key(kind, number):
    kind = BILL_TYPES.get(kind.strip())
    return (kind, int(number)) if kind and str(number).isdigit() else None


def side(cast):
    return {"yea": "Y", "aye": "Y", "nay": "N", "no": "N", "guilty": "Y", "not guilty": "N"}.get(cast.lower(), "")


def load_house(members, historical, community):
    rolls, votes = [], []
    for congress, session, year in fetch.sessions():
        folder = os.path.join(CACHE, f"house/{year}")
        # A session that has not held a roll call yet has no folder.
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            root = ET.fromstring(read(f"house/{year}/{name}"))
            meta = root.find("vote-metadata")
            number = int(text(meta, "rollcall-num"))
            day, month, yyyy = text(meta, "action-date").split("-")
            legis = text(meta, "legis-num")
            match = re.match(r"^([A-Z ]+?) (\d+)$", legis)
            bill = bill_key(match.group(1), match.group(2)) if match else None
            totals = meta.find("vote-totals/totals-by-vote")
            roll_id = f"h{year}-{number}"
            clock = meta.find("action-time").get("time-etz", "") if meta.find("action-time") is not None else ""
            casts = []
            for recorded in root.iter("recorded-vote"):
                who = recorded.find("legislator")
                bioguide, cast = who.get("name-id"), text(recorded, "vote")
                if not bioguide:
                    continue
                if bioguide not in members:
                    former(members, bioguide, "H", who.get("party", ""), who.get("state", ""), who.get("unaccented-name", "").split(" (")[0], "", historical, community)
                casts.append((bioguide, cast, who.get("party", "")[:1]))
            # Quorum calls and the election of the Speaker name no measure; the question is all there is.
            subject = LABELS[bill[0]] + f" {bill[1]}" if bill else legis.title() or text(meta, "vote-question")
            bill = bill and (congress,) + bill
            rolls.append(dict(
                id=roll_id, chamber="H", congress=congress, year=year, number=number, date=f"{yyyy}-{MONTHS[month]:02d}-{int(day):02d}", time=clock,
                question=text(meta, "vote-question"), required=text(meta, "vote-type"), result=text(meta, "vote-result"),
                title=text(meta, "vote-desc"), subject=subject, bill=bill, kind="bill" if bill else "procedure",
                yeas=int(text(totals, "yea-total", "0") or 0), nays=int(text(totals, "nay-total", "0") or 0),
                present=int(text(totals, "present-total", "0") or 0), not_voting=int(text(totals, "not-voting-total", "0") or 0),
                url=f"https://clerk.house.gov/Votes/{year}{number}", source_url=f"https://clerk.house.gov/evs/{year}/roll{number:03d}.xml",
                casts=casts))
    return rolls


def load_senate(members, historical, community):
    by_lis = {m["lis"]: m["id"] for m in members.values() if m["lis"]}
    for record in list(community.values()) + list(historical.values()):
        if record["id"].get("lis"):
            by_lis.setdefault(record["id"]["lis"], record["id"]["bioguide"])
    rolls, unknown = [], set()
    for congress, session, year in fetch.sessions():
        folder = os.path.join(CACHE, f"senate/{congress}_{session}")
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            root = ET.fromstring(read(f"senate/{congress}_{session}/{name}"))
            number = int(text(root, "vote_number"))
            when = datetime.datetime.strptime(re.sub(r"\s+", " ", text(root, "vote_date")), "%B %d, %Y, %I:%M %p")
            kind_, doc_number = text(root, "document/document_type"), text(root, "document/document_number")
            amendment = text(root, "amendment/amendment_number")
            target = text(root, "amendment/amendment_to_document_number")
            bill = bill_key(kind_, doc_number)
            if not bill and target:
                match = re.match(r"^(.*?)\s*(\d+)$", target)
                bill = bill_key(match.group(1), match.group(2)) if match else None
            title = text(root, "vote_title") or text(root, "vote_document_text")
            described = text(root, "vote_document_text") or text(root, "document/document_title") or text(root, "amendment/amendment_purpose")
            if kind_ == "PN":
                kind, subject = "nomination", f"PN{doc_number}"
            elif bill:
                kind, subject = "bill", LABELS[bill[0]] + f" {bill[1]}"
            else:
                kind, subject = "procedure", text(root, "document/document_name") or amendment or "Senate procedure"
            if amendment and bill:
                subject = f"{amendment} to {subject}"
            casts = []
            for voter in root.iter("member"):
                lis = text(voter, "lis_member_id")
                bioguide = by_lis.get(lis)
                if not bioguide:
                    unknown.add(lis)
                    continue
                if bioguide not in members:
                    former(members, bioguide, "S", text(voter, "party"), text(voter, "state"), text(voter, "last_name"), text(voter, "first_name"), historical, community)
                casts.append((bioguide, text(voter, "vote_cast"), text(voter, "party")[:1]))
            count = root.find("count")
            bill = bill and (congress,) + bill
            rolls.append(dict(
                id=f"s{year}-{number}", chamber="S", congress=congress, year=year, number=number, date=when.strftime("%Y-%m-%d"), time=when.strftime("%H:%M"),
                question=senate_question(root), required=text(root, "majority_requirement"),
                result=text(root, "vote_result"), title=described or title, subject=subject, bill=bill, kind=kind,
                yeas=int(text(count, "yeas", "0") or 0), nays=int(text(count, "nays", "0") or 0),
                present=int(text(count, "present", "0") or 0), not_voting=int(text(count, "absent", "0") or 0),
                url=f"https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{number:05d}.htm",
                source_url=f"https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{number:05d}.xml",
                casts=casts))
    return rolls, unknown


def tally(rolls, members):
    """Party tallies per roll call, and for each member how often they voted with most of their party.

    A roll call counts when the member's party had more yeas than nays or the reverse; quorum calls, ties
    and votes cast by name (electing a Speaker) have no party line. A "split" is one where most Democrats
    and most Republicans voted opposite ways.
    """
    stats = {m: dict(w=0, a=0, missed=0, eligible=0, sw=0, sc=0, monthly={}, series=[]) for m in members}
    lines = {}
    for roll in sorted(rolls, key=lambda r: (r["date"], r["time"], r["number"])):
        party = {"D": [0, 0], "R": [0, 0], "I": [0, 0]}
        # The party is the one the chamber recorded on the day, so a later switch does not rewrite old tallies.
        # An independent is measured against the party they caucus with.
        group_of = lambda bioguide, listed: listed if listed in ("D", "R") else members[bioguide]["caucus"]  # noqa: E731
        for bioguide, cast, listed in roll["casts"]:
            which = side(cast)
            if which:
                party[listed if listed in ("D", "R") else "I"][0 if which == "Y" else 1] += 1
        caucus = {"D": [0, 0], "R": [0, 0]}
        for bioguide, cast, listed in roll["casts"]:
            which, group = side(cast), group_of(bioguide, listed)
            if which and group in caucus:
                caucus[group][0 if which == "Y" else 1] += 1
        position = {g: ("Y" if c[0] > c[1] else "N" if c[1] > c[0] else "") for g, c in caucus.items()}
        split = bool(position["D"] and position["R"] and position["D"] != position["R"])
        roll.update(d_yea=party["D"][0], d_nay=party["D"][1], r_yea=party["R"][0], r_nay=party["R"][1],
                    i_yea=party["I"][0], i_nay=party["I"][1], split=int(split))
        for bioguide, cast, listed in roll["casts"]:
            which, line = side(cast), position.get(group_of(bioguide, listed), "")
            stat = stats[bioguide]
            # Present is a recorded vote on neither side: it is not a missed vote and has no party line to follow.
            if not line or (not which and cast.lower() != "not voting"):
                lines[(roll["id"], bioguide)] = None
                continue
            stat["eligible"] += 1
            if not which:
                stat["missed"] += 1
                lines[(roll["id"], bioguide)] = None
                continue
            agreed = which == line
            lines[(roll["id"], bioguide)] = int(agreed)
            stat["w" if agreed else "a"] += 1
            if split:
                stat["sc"] += 1
                stat["sw"] += int(agreed)
            month = stat["monthly"].setdefault(roll["date"][:7], [0, 0])
            month[0 if agreed else 1] += 1
            stat["series"].append(round(stat["w"] / (stat["w"] + stat["a"]) * 100, 2))
    for stat in stats.values():
        # The chart needs the shape, not every point.
        series = stat["series"]
        step = max(len(series) // 120, 1)
        stat["series"] = series[::step] + ([series[-1]] if series and (len(series) - 1) % step else [])
    return stats, lines


# ---------------------------------------------------------------- bills

def senate_question(root):
    """The Senate files a vote to agree to the House's changes under the bare question "On the Motion"; the vote's
    title says which motion. A motion to concur is the vote that passes the measure, so it is named."""
    question, title = text(root, "question") or text(root, "vote_question_text"), text(root, "vote_title")
    return f"On the {title}" if question == "On the Motion" and title.startswith("Motion to Concur") else question


DRAFT_NOTE = re.compile(r"^The following analysis is based on draft bill text[^.]*\.\s*", re.I)


def summary_text(raw):
    """A CRS summary as plain sentences. The record opens with the bill's title in bold, and sometimes with a note
    that the analysis was written from a draft; neither is part of the summary."""
    kept = []
    for part in re.split(r"</p\s*>", raw or "", flags=re.I):
        if not kept:
            part = re.sub(r"^\s*(<p[^>]*>)?(\s*<(b|strong)>.*?</(b|strong)>)+", "", part, flags=re.I | re.S)
        text = DRAFT_NOTE.sub("", re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", part))).strip())
        if text:
            kept.append(text)
    return " ".join(kept)


def short_titles(bill, title):
    """The short title to show, every short title the whole measure has carried, and the short title it had before the
    other chamber's amendment put a differently named measure in its place (None when that did not happen).

    Titles "for portions of this bill" name one division of a package and are left out. When the other chamber
    amended the bill, its amendment's titles name what the measure now is; otherwise the title Congress.gov
    displays does, and the shortest title written beside it is its acronym form ("POWER Act of 2025")."""
    kinds, title = {}, title.rstrip(".")
    for item in bill.iterfind("titles/item"):
        kind = text(item, "titleType")
        if "Short Title" in kind and "portion" not in kind and text(item, "title"):
            kinds.setdefault(kind, []).append(text(item, "title").rstrip("."))
    names = list(dict.fromkeys(name for group in kinds.values() for name in group))
    amended = [name for kind, group in kinds.items() if "Engrossed Amendment" in kind for name in group]
    earlier = {name.lower() for kind, group in kinds.items() if not re.search("Engrossed Amendment|ENR|Enacted", kind) for name in group}
    if amended:
        was = None
        if not any(name.lower() in earlier for name in amended):
            # What the bill was called when its own chamber passed it, or failing that reported or introduced it.
            first = next((group for stage in ("Passed", "Reported", "Introduced") for kind, group in kinds.items()
                          if f"as {stage}" in kind), [])
            was = min(first, key=len) if first else ""
        return (title if title in amended else min(amended, key=len)), names, was
    beside = [name for group in kinds.values() if title in group for name in group]
    return (min(beside or names, key=len) if names else ""), names, None


def load_bills(db, needed, members):
    fetch.bills(sorted(needed))
    loaded, missing = 0, []
    for congress, kind, number in sorted(needed):
        id_ = bill_id(congress, kind, number)
        label = f"{LABELS[kind]} {number}" + earlier(congress)
        url = f"https://www.congress.gov/bill/{congress}th-congress/{SLUGS[kind]}/{number}"
        source = f"https://www.govinfo.gov/bulkdata/BILLSTATUS/{congress}/{kind}/BILLSTATUS-{congress}{kind}{number}.xml"
        path = os.path.join(CACHE, f"bills/{congress}/{kind}{number}.xml")
        if not os.path.exists(path):
            missing.append(label)
            db.execute("INSERT INTO bill VALUES (?,?,?,?,?,?,'','','','','','','','','',0,0,'','','','','',0,?,?,?,'','','',0,0,'','','',?)",
                       (id_, kind, number, label, needed[(congress, kind, number)], "", url, source,
                        words(label, id_, needed[(congress, kind, number)]), congress))
            continue
        bill = ET.fromstring(read(f"bills/{congress}/{kind}{number}.xml")).find("bill")
        title = text(bill, "title")
        short, names, was = short_titles(bill, title)
        # Search knows a package by its divisions' names as well.
        names += [text(item, "title") for item in bill.iterfind("titles/item") if "Short Title" in text(item, "titleType")]
        sponsor = bill.find("sponsors/item")
        actions = []
        for item in bill.iterfind("actions/item"):
            actions.append((text(item, "actionDate"), text(item, "actionTime"), plain(text(item, "text")), text(item, "sourceSystem/name"),
                            text(item, "actionCode"), text(item, "type")))
        # Congress.gov repeats a floor action once per source system; keep one line per date and text.
        seen, unique = set(), []
        for action in sorted(actions, key=lambda a: (a[0], a[1])):
            if (action[0], action[2]) not in seen:
                seen.add((action[0], action[2]))
                unique.append(action)
        # The Library of Congress writes one summary line for each step; floor chatter ("rule passed House",
        # "failed of passage") is ignored by reading only those lines.
        stage = dict(house_passed="", senate_passed="", presented="", law="", vetoed="", failed="", failed_in="", differences="", tabled=0)
        amended_by = ""
        # The House's passage line does not always say it amended a Senate bill; the message it sends back does.
        sent = {m.group(1) for m in (re.match(r"message on (house|senate) action received in (?:house|senate) and at desk: "
                                              r"(?:house|senate) amendments? to", a[2].lower()) for a in unique) if m}
        for date, _, line, origin, code, type_ in unique:
            lower = line.lower()
            for chamber in ("house", "senate"):
                if lower.startswith(f"passed/agreed to in {chamber}"):
                    first = not stage["house_passed"] and not stage["senate_passed"]
                    stage[f"{chamber}_passed"] = stage[f"{chamber}_passed"] or date
                    stage["failed"], stage["failed_in"], stage["tabled"] = "", "", 0
                    # The second chamber changing the text sends it back to the first.
                    amended_by = chamber if not first and (re.search(r"with an amendment|with amendments|in lieu", lower) or chamber in sent) else ""
                elif lower.startswith(f"failed of passage/not agreed to in {chamber}"):
                    stage["failed"], stage["failed_in"], stage["tabled"] = date, chamber, 0
            # Tabling a measure disposes of it without a vote on passage; the Library writes no summary line for it.
            if re.match(r"on motion to table( the measure)? agreed to", lower):
                stage["failed"], stage["failed_in"], stage["tabled"] = date, "house", 1
            if lower.startswith("resolving differences") and amended_by:
                if re.search(r"disagree|conference|conferees", lower):
                    # The chambers are negotiating; neither simply owes the other a vote.
                    amended_by = "conference"
                elif re.search(r"agreed to|concur", lower):
                    amended_by = ""
            if lower.startswith("presented to president"):
                stage["presented"] = stage["presented"] or date
                amended_by = ""
            if lower.startswith("became public law"):
                stage["law"] = stage["law"] or date
            if lower.startswith("vetoed by president"):
                stage["vetoed"] = stage["vetoed"] or date
        # A vote in the first chamber before the second put another measure in the bill was on the earlier text.
        rewritten = (stage["senate_passed"] if kind.startswith("h") else stage["house_passed"]) if was is not None else ""
        stage["differences"] = {"house": "senate", "senate": "house", "conference": "conference"}.get(amended_by, "")
        amendment = int(kind in ("hjres", "sjres") and title.lower().startswith("proposing an amendment to the constitution"))
        summaries = sorted(bill.iterfind("summaries/summary"), key=lambda s: text(s, "actionDate"))
        summary = ""
        if summaries:
            raw = text(summaries[-1], "cdata/text") or text(summaries[-1], "text")
            summary = summary_text(raw)
        # The last summary written before the rewrite describes what the earlier votes were on.
        before = [s for s in summaries if rewritten and text(s, "actionDate") < rewritten]
        summary_was = summary_text(text(before[-1], "cdata/text") or text(before[-1], "text")) if before else ""
        if before and before[-1] is summaries[-1]:
            summary = ""  # nothing has been written about the rewritten measure yet
        cosponsors = list(bill.iterfind("cosponsors/item"))
        db.execute("INSERT INTO bill VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?)", (
            id_, kind, number, label, title, short, text(sponsor, "bioguideId"),
            " ".join(p for p in [text(sponsor, "firstName"), text(sponsor, "lastName")] if p).title() if sponsor is not None and text(sponsor, "lastName").isupper()
            else " ".join(p for p in [text(sponsor, "firstName"), text(sponsor, "lastName")] if p),
            text(sponsor, "party"), text(sponsor, "state") + (f"-{text(sponsor, 'district')}" if text(sponsor, "district") else ""),
            text(bill, "introducedDate"), text(bill, "policyArea/name"), text(bill, "latestAction/actionDate"),
            plain(text(bill, "latestAction/text")), summary, len(cosponsors), len(unique), stage["house_passed"], stage["senate_passed"],
            stage["presented"], stage["law"], stage["vetoed"], url, source, words(label, id_, f"{kind} {number}", short, title, *names),
            stage["failed"], stage["failed_in"], stage["differences"], amendment, stage["tabled"], rewritten, was or "", summary_was, congress))
        db.executemany("INSERT INTO bill_action VALUES (?,?,?,?,?)",
                       [(id_, i, a[0], a[2], a[3]) for i, a in enumerate(unique)])
        rows = []
        for i, item in enumerate(sorted(cosponsors, key=lambda c: text(c, "sponsorshipDate"))):
            name = " ".join(p for p in [text(item, "firstName"), text(item, "lastName")] if p)
            rows.append((id_, i, text(item, "bioguideId"), name.title() if name.isupper() else name, text(item, "party"),
                         text(item, "state") + (f"-{text(item, 'district')}" if text(item, "district") else ""),
                         text(item, "sponsorshipDate"), int(text(item, "isOriginalCosponsor") == "True")))
        db.executemany("INSERT INTO cosponsor VALUES (?,?,?,?,?,?,?,?)", rows)
        loaded += 1
    return loaded, missing


# ---------------------------------------------------------------- money

MONEY_CYCLES, ELECTION_YEARS, ZIP_CONGRESS = [], [], []


def load_money(db, members):
    """FEC all-candidates summary files, one row per candidate ID and two-year cycle."""
    matched, unmatched = set(), []
    for cycle in fetch.cycles():
        short = str(cycle)[2:]
        # The FEC opens a cycle's file once candidates have filed in it.
        if not os.path.exists(os.path.join(CACHE, f"fec/weball{short}.zip")):
            continue
        MONEY_CYCLES.append(cycle)
        with zipfile.ZipFile(os.path.join(CACHE, f"fec/weball{short}.zip")) as archive:
            rows = [line.split("|") for line in archive.read(archive.namelist()[0]).decode("latin1").splitlines() if line]
        table = {row[0]: row for row in rows}
        by_seat = {}
        for row in rows:
            by_seat.setdefault((row[0][0], row[18], row[19]), []).append(row)
        for member in members.values():
            if not member["current"]:
                continue
            ids = [i for i in member["fec"] if i in table]
            if not ids:
                # No crosswalk ID on file: fall back to the incumbent with the same last name in the same seat.
                office = "S" if member["chamber"] == "S" else "H"
                district = "00" if office == "S" else f"{member['district']:02d}"
                last = key(member["last"].split(" ")[0])
                ids = [row[0] for row in by_seat.get((office, member["state"], district), []) if key(row[1].split(",")[0]) == last]
            for fec_id in ids:
                row = table[fec_id]
                if key(row[1].split(",")[0])[:5] != key(member["last"])[:5] and key(member["last"].split(" ")[0]) not in key(row[1]):
                    continue
                numbers = [float(v or 0) for v in (row[5], row[7], row[10], row[16], row[17], row[25], row[26], row[11])]
                if not any(numbers):
                    continue
                month, day, year = (row[27].split("/") + ["", "", ""])[:3]
                db.execute("INSERT OR REPLACE INTO money VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    member["id"], cycle, fec_id, row[1].title(), fec_id[0], *numbers,
                    f"{year}-{month}-{day}" if year else "", f"https://www.fec.gov/data/candidate/{fec_id}/?cycle={cycle}"))
                matched.add(member["id"])
    unmatched = sorted(m["name"] for m in members.values() if m["current"] and m["id"] not in matched)
    return unmatched


# ---------------------------------------------------------------- elections

def load_elections(db, members):
    # Election day is the Tuesday after the first Monday of November.
    dates = {year: f"{year}-11-{2 + (7 - datetime.date(year, 11, 1).weekday()) % 7:02d}" for year in fetch.election_years()}
    contests = {}
    for year in dates:
        path = os.path.join(CACHE, f"elections/statistics{year}.pdf")
        if not os.path.exists(path):
            continue  # the Clerk has not published this election yet
        try:
            found = elections.contests(path, year)
        except Exception as error:
            found = {}
            print("election report not read:", year, error, flush=True)
        # A report laid out in a way this cannot read is left out whole rather than shown in part.
        if sum(k[2] == "H" for k in found) < 400:
            print("election report left out:", year, len(found), "contests read", flush=True)
            continue
        contests.update(found)
        ELECTION_YEARS.append(year)
    have = sorted(ELECTION_YEARS, reverse=True)
    linked, missing = {}, []

    def find(member, year, office, district):
        last = key(member["last"].split(" ")[0])
        best = None
        for (y, state, o, d, special, _), contest in contests.items():
            if (y, state, o) != (year, member["state"], office) or (office == "H" and d != district):
                continue
            rows = [c for c in contest["candidates"] if not c["name"][:1].isdigit()]
            for candidate in rows:
                if last in key(candidate["name"]) and candidate["votes"] == max(c["votes"] for c in rows):
                    held = datetime.datetime.strptime(contest["date"], "%B %d, %Y").strftime("%Y-%m-%d") if contest["date"] else ""
                    best = ((y, state, o, d, special, _), rows, contest["page"], candidate["name"], contest["round"], held)
        return best

    for member in members.values():
        if not member["current"]:
            continue
        if member["chamber"] == "H":
            # The newest published election: the one that seated them, or until the Clerk reports it, the one before.
            tries = [(y, "H", member["district"]) for y in have[:1]]
        else:
            # Class 1 was elected in 2024, class 2 in 2020, class 3 in 2022, and every six years from each.
            regular = [y for y in have if member["senate_class"] and (y - {1: 2024, 2: 2020, 3: 2022}[member["senate_class"]]) % 6 == 0][:1]
            tries = [(y, "S", 0) for y in regular + [y for y in have if y not in regular]]
        found = None
        for year, office, district in tries:
            if dates[year] > (member["term_start"] or "9999") and member["chamber"] == "S" and year != tries[0][0]:
                continue
            found = find(member, year, office, district)
            if found:
                break
        if not found:
            missing.append(member["name"])
            continue
        (year, state, office, district, special, _), rows, page, winner, stage, when = found
        election_id = f"{year}-{state}-{office}{district}" + ("-special" if special else "")
        if election_id not in linked:
            linked[election_id] = True
            db.execute("INSERT INTO election VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                election_id, year, when or dates[year], state, office, district, int(bool(special)), sum(c["votes"] for c in rows), page,
                f"https://clerk.house.gov/member_info/electionInfo/{year}/statistics{year}.pdf#page={page}", stage))
            ordered = sorted(rows, key=lambda c: -c["votes"])
            db.executemany("INSERT INTO candidate VALUES (?,?,?,?,?,?)", [
                (election_id, i, c["name"], c["party"], c["votes"], member["id"] if c["name"] == winner else None)
                for i, c in enumerate(ordered)])
        member["election_id"] = election_id
    return sorted(missing)


# ---------------------------------------------------------------- places

FIPS = {"01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC", "12": "FL", "13": "GA",
        "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD", "25": "MA",
        "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY",
        "37": "NC", "38": "ND", "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX",
        "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "60": "AS", "66": "GU", "69": "MP", "72": "PR",
        "78": "VI"}


def load_zips(db):
    """Each ZIP code tabulation area and the districts it overlaps, with the share of its area in each."""
    rows, areas = [], {}
    # The newest Congress whose lines the Census Bureau has published.
    drawn = max(c for c in fetch.congresses() if os.path.exists(os.path.join(CACHE, f"census/zcta_cd{c}.txt")))
    ZIP_CONGRESS.append(drawn)
    for line in read(f"census/zcta_cd{drawn}.txt").decode("utf-8-sig").splitlines()[1:]:
        cells = line.split("|")
        state, zcta = FIPS.get(cells[1][:2]), cells[8]
        if not state or not zcta or cells[1][2:] == "ZZ":
            continue
        district = int(cells[1][2:])
        part = int(cells[15]) + int(cells[16])
        rows.append((zcta, state, 0 if district == 98 else district, part))
        areas[zcta] = areas.get(zcta, 0) + part
    db.executemany("INSERT OR REPLACE INTO zip VALUES (?,?,?,?)",
                   [(z, s, d, round(part / areas[z], 4) if areas[z] else 1.0) for z, s, d, part in rows])
    return len(areas)


def save_photos(members, folder):
    """Shrink each current member's portrait into the app bundle; members without one get initials in the app.

    Two sizes: a 160px square for rows, and a 360x440 portrait in `PortraitsLarge` for the top of a person's page.
    """
    from PIL import Image
    large = os.path.join(os.path.dirname(folder), "PortraitsLarge")
    os.makedirs(folder, exist_ok=True)
    os.makedirs(large, exist_ok=True)
    for member in members.values():
        source = os.path.join(CACHE, f"photos/{member['id']}.jpg")
        target = os.path.join(folder, f"{member['id']}.jpg")
        if member["current"] and os.path.exists(source) and not os.path.exists(target):
            image = Image.open(source).convert("RGB")
            side = min(image.size)
            # A square from the top of the frame keeps the face.
            image.crop(((image.width - side) // 2, 0, (image.width + side) // 2, side)).resize((160, 160), Image.LANCZOS).save(target, quality=72, optimize=True)
        source = os.path.join(CACHE, f"photos-large/{member['id']}.jpg")
        target = os.path.join(large, f"{member['id']}.jpg")
        if member["current"] and os.path.exists(source) and not os.path.exists(target):
            Image.open(source).convert("RGB").resize((360, 440), Image.LANCZOS).save(target, quality=70, optimize=True, progressive=True)


def carry_photos(db, members, folder):
    """Portraits the app does not ship with, put in the database itself.

    A member seated after the app was released (a new Congress, a special election) has no picture in the app.
    Where this build is not writing into the app's own folders, their two portraits travel with the records.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    listing = os.path.join(here, "shipped.txt")
    bundle = os.path.join(here, "..", "Civic", "Portraits")
    if os.path.realpath(bundle) == os.path.realpath(folder):
        # Writing the app's own folder: note what it now ships, for the copy of these scripts that publishes the feed.
        with open(listing, "w") as handle:
            handle.write("".join(sorted(name.split(".")[0] + "\n" for name in os.listdir(folder) if name.endswith(".jpg"))))
        return 0
    if os.path.isdir(bundle):
        shipped = {name.split(".")[0] for name in os.listdir(bundle)}
    else:
        with open(listing) as handle:
            shipped = set(handle.read().split())
    rows = []
    for member in members.values():
        small = os.path.join(folder, f"{member['id']}.jpg")
        large = os.path.join(os.path.dirname(folder), "PortraitsLarge", f"{member['id']}.jpg")
        if member["current"] and os.path.exists(small) and member["id"] not in shipped:
            with open(small, "rb") as handle:
                picture = handle.read()
            tall = None
            if os.path.exists(large):
                with open(large, "rb") as handle:
                    tall = handle.read()
            rows.append((member["id"], picture, tall))
    db.executemany("INSERT INTO portrait VALUES (?,?,?)", rows)
    return len(rows)


# ---------------------------------------------------------------- build

def main():
    # Build beside the old file and swap at the end, so a failed refresh leaves the last good database in place.
    building = OUT + ".building"
    if os.path.exists(building):
        os.remove(building)
    db = sqlite3.connect(building)
    db.executescript(SCHEMA)
    fetched = json.loads(read("fetched.json"))["fetched"]

    seated = fetch.seated()
    members, vacancies, community, historical = load_members(db)
    house = load_house(members, historical, community)
    senate, unknown = load_senate(members, historical, community)
    rolls = house + senate
    stats, lines = tally(rolls, members)

    needed = {}
    for roll in rolls:
        if roll["bill"]:
            needed.setdefault(roll["bill"], roll["title"])
    loaded, missing_bills = load_bills(db, needed, members)
    named = {row[0]: row[1:] for row in db.execute("SELECT id, CASE WHEN short != '' THEN short ELSE title END, rewritten, was FROM bill")}

    for roll in rolls:
        of = bill_id(*roll["bill"]) if roll["bill"] else None
        name, rewritten, was = named.get(of, ("", "", ""))
        # A vote from before the rewrite is found by what the bill was called then.
        name = was if roll["date"] < rewritten else name
        numbered = roll["subject"] + (earlier(roll["congress"]) if of or roll["kind"] == "nomination" else "")
        db.execute("INSERT INTO roll VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            roll["id"], roll["chamber"], roll["year"], roll["number"], roll["date"], roll["time"], roll["question"], roll["required"],
            roll["result"], roll["title"], numbered, of, roll["kind"], roll["yeas"], roll["nays"], roll["present"],
            roll["not_voting"], roll["d_yea"], roll["d_nay"], roll["r_yea"], roll["r_nay"], roll["i_yea"], roll["i_nay"], roll["split"],
            roll["url"], roll["source_url"],
            words(roll["subject"], roll["subject"].replace(".", ""), roll["title"], name, roll["question"],
                  f"roll {roll['number']} vote {roll['number']}", "house" if roll["chamber"] == "H" else "senate"), roll["congress"]))
        db.executemany("INSERT OR REPLACE INTO vote VALUES (?,?,?,?,?)",
                       [(roll["id"], bioguide, cast, lines.get((roll["id"], bioguide)), listed) for bioguide, cast, listed in roll["casts"]])

    no_money = load_money(db, members)
    no_election = load_elections(db, members)

    zips = load_zips(db)
    photos = os.path.join(os.path.dirname(OUT), "..", "Portraits")
    save_photos(members, photos)
    carry_photos(db, members, photos)
    have = {name.split(".")[0] for name in os.listdir(photos)} if os.path.isdir(photos) else set()
    for member in members.values():
        stat = stats[member["id"]]
        db.execute("INSERT INTO member VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            member["id"], member["current"], member["chamber"], member["name"], member["first"], member["last"], member["party"],
            member["caucus"], member["state"], member["state_name"], member["district"], member["seat"], member["voting"],
            member["birthday"], member["since"], member["term_start"], member["term_end"], member["senate_class"], member["lis"],
            member["phone"], member["office"], member["url"], member["hometown"], int(member["id"] in have), member.get("election_id"),
            words(member["name"], member["first"], member["last"], member["state_name"], member["seat"], member["party"],
                  "senator senate" if member["chamber"] == "S" else "representative house", member["id"]),
            member["source_url"], stat["w"], stat["a"], stat["missed"], stat["eligible"], stat["sw"], stat["sc"],
            json.dumps(sorted([k, v[0], v[1]] for k, v in stat["monthly"].items())), json.dumps(stat["series"])))

    current = [m for m in members.values() if m["current"]]
    count = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
    house_n, senate_n = len(house), len(senate)
    listed = lambda years: ", ".join(str(y) for y in years)  # noqa: E731
    first_year, last_year = min(r["year"] for r in rolls), max(r["year"] for r in rolls)
    span = f"{first_year}–{last_year}"
    sources = [
        ("house-clerk", "house clerk", "clerk.house.gov", f"every house roll call, {span}", "https://clerk.house.gov/Votes",
         "official", "votes", house_n, f"{house_n} roll calls"),
        ("senate", "u.s. senate", "senate.gov", f"every senate roll call, {span}", "https://www.senate.gov/legislative/votes_new.htm",
         "official", "votes", senate_n, f"{senate_n} roll calls"),
        ("house-members", "house clerk", "clerk.house.gov", "house members, offices and committee seats", "https://clerk.house.gov/Members",
         "official", "members", sum(m["chamber"] == "H" for m in current), f"{sum(m['chamber'] == 'H' for m in current)} members"),
        ("senate-members", "u.s. senate", "senate.gov", "senators, offices and committee seats", "https://www.senate.gov/senators/",
         "official", "members", sum(m["chamber"] == "S" for m in current), f"{sum(m['chamber'] == 'S' for m in current)} senators"),
        ("govinfo", "government publishing office", "govinfo.gov", "bill status: sponsors, actions and summaries", "https://www.govinfo.gov/bulkdata/BILLSTATUS",
         "official", "bills", loaded, f"{loaded} bills and resolutions"),
        ("fec", "federal election commission", "fec.gov", "campaign money by two-year cycle", "https://www.fec.gov/data/browse-data/?tab=bulk-data",
         "official", "money", count("SELECT COUNT(DISTINCT member_id) FROM money"), f"{count('SELECT COUNT(DISTINCT member_id) FROM money')} members · {listed(sorted(MONEY_CYCLES))} cycles"),
        ("clerk-elections", "house clerk", "clerk.house.gov", "certified election statistics", "https://history.house.gov/Institution/Election-Statistics/Election-Statistics/",
         "official", "races", count("SELECT COUNT(*) FROM election"), f"{count('SELECT COUNT(*) FROM election')} contests · {listed(ELECTION_YEARS)}"),
        ("census", "census bureau", "census.gov", "which house districts each zip code area overlaps", "https://www.census.gov/geographies/reference-files/time-series/geo/relationship-files.2020.html",
         "official", "places", zips, f"{zips} zip code areas · {ordinal(ZIP_CONGRESS[0])} congress districts"),
        ("congress-legislators", "congress-legislators", "github.com/unitedstates", "birthdays, first terms and the fec id for each member",
         "https://github.com/unitedstates/congress-legislators", "community", "members", len(current), "public domain"),
        ("images", "images of congress", "github.com/unitedstates", "official portraits", "https://github.com/unitedstates/images",
         "community", "photos", sum(m["id"] in have for m in current), "public domain"),
    ]
    db.executemany("INSERT INTO source VALUES (?,?,?,?,?,?,?,?,?,?,?)", [row + (fetched, i) for i, row in enumerate(sources)])

    gaps = []
    if vacancies:
        gaps.append(f"{len(vacancies)} house seats are vacant in the clerk's list: {', '.join(vacancies)}.")
    if no_money:
        gaps.append(f"no fec totals matched for {len(no_money)} members: {', '.join(no_money)}.")
    if no_election:
        gaps.append(f"no certified result on file for {len(no_election)} members in the clerk's {listed(ELECTION_YEARS)} reports (seats filled since by special election or appointment, unopposed seats the report lists without votes, and runoffs): {', '.join(no_election)}.")
    if missing_bills:
        gaps.append(f"{len(missing_bills)} voted measures have no bill status file at govinfo: {', '.join(missing_bills)}.")
    if unknown:
        gaps.append(f"{len(unknown)} senate voter ids could not be matched to a person: {', '.join(sorted(unknown))}.")
    without = [m["name"] for m in current if m["id"] not in have]
    if without:
        gaps.append(f"{len(without)} members have no public-domain portrait and show initials.")
    gaps.append("a zip code can cross district lines; civic lists every district the census bureau says it overlaps, largest share first.")
    for year in [y for y in fetch.election_years() + [fetch.election_years()[-1] + 2] if y not in ELECTION_YEARS and f"{y}-11" <= fetched[:7]]:
        gaps.append(f"{year} general election results are not included; the clerk has not published its certified statistics for that election.")
    if ZIP_CONGRESS[0] != seated:
        gaps.append(f"zip codes are matched to the {ordinal(ZIP_CONGRESS[0])} congress's district lines; the census bureau has not published the {ordinal(seated)}'s. a state that redrew its map can show the wrong district.")
    if len(fetch.congresses()) > 1:
        gaps.append(f"votes and bills are the {ordinal(seated - 1)} and {ordinal(seated)} congresses'. members, committees and seats are the {ordinal(seated)}'s; a bill number starts over each congress, so each bill and vote names its congress.")
    gaps.append("nominations and procedural votes open the roll call only; they have no bill record.")
    positions.download()
    scored = positions.load(db, fetched)
    gaps.append(positions.GAP.format(scored=scored["scored_rolls"], rolls=len(rolls)))
    db.executemany("INSERT INTO gap VALUES (?,?)", list(enumerate(gaps)))

    last = max(r["date"] for r in rolls)
    meta = dict(format=FORMAT, fetched=fetched, congress=seated, first_congress=fetch.congresses()[0], first_year=first_year, last_year=last_year, last_vote=last,
                zip_congress=ZIP_CONGRESS[0], election_years=listed(ELECTION_YEARS), money_cycles=listed(sorted(MONEY_CYCLES)),
                members=len(current), house=sum(m["chamber"] == "H" for m in current), senate=sum(m["chamber"] == "S" for m in current),
                house_rolls=house_n, senate_rolls=senate_n, bills=loaded, votes=count("SELECT COUNT(*) FROM vote"))
    db.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    db.commit()
    db.execute("VACUUM")
    db.close()
    os.replace(building, OUT)
    print(json.dumps(meta, indent=1))
    for gap in gaps:
        print("-", gap[:600])
    print("size", os.path.getsize(OUT))


if __name__ == "__main__":
    main()
