#!/usr/bin/env python3
"""Download the official records the Civic database is built from into a raw cache.

Nothing here needs an API key. Every file is saved exactly as published, beside the URL it came from.
Usage: python3 data/fetch.py [cache_dir]   (default ~/civic-data/raw)
"""
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request

CACHE = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/civic-data/raw")
AGENT = "Mozilla/5.0 (civic-app records build; contact via github.com/jerryj6/civic-app)"
# The Congress the first records were built from. Nothing here names the newest: that is read from the Clerk's list.
FIRST = int(os.environ.get("CIVIC_FIRST_CONGRESS", 119))


def years(congress):
    """The calendar year of each session of a Congress: the 119th sat in 2025 and 2026."""
    return {1: 1787 + 2 * congress, 2: 1788 + 2 * congress}


def seated():
    """The Congress now sitting, as the Clerk's member list numbers it."""
    with open(os.path.join(CACHE, "members/house_MemberData.xml"), "rb") as handle:
        return int(re.search(rb"<congress-num>(\d+)</congress-num>", handle.read()).group(1))


def congresses():
    """The Congresses covered: the one sitting and the one before it, so a new Congress never opens on an empty record."""
    return range(max(FIRST, seated() - 1), seated() + 1)


def sessions():
    """(congress, session, year) for both sessions of every Congress covered. One that has not met yet has no votes to find."""
    return [(congress, session, year) for congress in congresses() for session, year in years(congress).items()]


def get(url, path, refresh=False, tries=6, must=None):
    """Fetch url into CACHE/path unless it is already there. Returns the bytes, or None for a 404."""
    full = os.path.join(CACHE, path)
    if os.path.exists(full) and not refresh:
        with open(full, "rb") as handle:
            return handle.read()
    last = None
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
            if must and must not in body:
                # The Clerk answers a roll call that does not exist with a 200 and an error stub.
                return None
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full + ".part", "wb") as handle:
                handle.write(body)
            os.replace(full + ".part", full)
            return body
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            last = error
            # A publisher that is turning requests away (403, 429, 503) wants a longer pause than a dropped connection.
            time.sleep(2 + attempt * 4 if error.code < 400 or error.code in (500, 502, 504) else 15 * (attempt + 1))
        except Exception as error:
            last = error
            time.sleep(2 + attempt * 4)
    raise RuntimeError(f"could not fetch {url}: {last}")


def many(jobs, workers):
    with cf.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(lambda job: get(*job), jobs))


def house_rolls():
    for _, _, year in sessions():
        # The Clerk numbers roll calls from 1 each year; walk forward until three in a row are missing.
        number, missing = 1, 0
        while missing < 3:
            batch = [(f"https://clerk.house.gov/evs/{year}/roll{n:03d}.xml", f"house/{year}/roll{n:03d}.xml", False, 6, b"<rollcall-vote>")
                     for n in range(number, number + 8)]  # asked for a few at a time: the Clerk turns a busy caller away
            for body in many(batch, 3):
                missing = 0 if body else missing + 1
            number += 8
        folder = os.path.join(CACHE, f"house/{year}")
        print("house", year, len(os.listdir(folder)) if os.path.isdir(folder) else 0, flush=True)


def senate_rolls():
    for congress, session, year in sessions():
        # Before a session's first vote the Senate answers with a page that lists none.
        menu = get(f"https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{congress}_{session}.xml",
                   f"senate/menu_{congress}_{session}.xml", refresh=True, must=b"<vote_summary>") or b""
        numbers = sorted(int(n) for n in re.findall(rb"<vote_number>(\d+)</vote_number>", menu))
        jobs = [(f"https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{n:05d}.xml",
                 f"senate/{congress}_{session}/vote_{n:05d}.xml") for n in numbers]
        many(jobs, 2)
        print("senate", year, len(jobs), flush=True)


def members():
    get("https://clerk.house.gov/xml/lists/MemberData.xml", "members/house_MemberData.xml", refresh=True)
    get("https://www.senate.gov/general/contact_information/senators_cfm.xml", "members/senators_cfm.xml", refresh=True)
    get("https://www.senate.gov/legislative/LIS_MEMBER/cvc_member_data.xml", "members/cvc_member_data.xml", refresh=True)
    roster = get("https://www.senate.gov/legislative/LIS_MEMBER/cvc_member_data.xml", "members/cvc_member_data.xml")
    for code in sorted(set(re.findall(rb'<committee code="(\w{4})', roster))):
        code = code.decode()
        get(f"https://www.senate.gov/general/committee_membership/committee_memberships_{code}.xml",
            f"members/senate_committees/{code}.xml", refresh=True)
    for name in ("legislators-current", "legislators-historical", "committees-current", "committee-membership-current"):
        get(f"https://unitedstates.github.io/congress-legislators/{name}.json", f"members/{name}.json", refresh=True)


def census():
    """Which congressional districts each ZIP code tabulation area overlaps, from the Census Bureau.

    The Bureau publishes one file per Congress, some time after it is seated; until the newest is there the
    last one published is used, and the database says which Congress's lines it holds.
    """
    for congress in reversed(congresses()):
        if get(f"https://www2.census.gov/geo/docs/maps-data/data/rel2020/cd-sld/tab20_cd{congress}20_zcta520_natl.txt",
               f"census/zcta_cd{congress}.txt", must=b"|"):
            return


def photos():
    """Public-domain official portraits, collected by the unitedstates/images project."""
    people = json.loads(get("https://unitedstates.github.io/congress-legislators/legislators-current.json", "members/legislators-current.json"))
    many([(f"https://unitedstates.github.io/images/congress/225x275/{p['id']['bioguide']}.jpg", f"photos/{p['id']['bioguide']}.jpg")
          for p in people], 8)
    # The larger frame is for the portrait at the top of a person's page.
    many([(f"https://unitedstates.github.io/images/congress/450x550/{p['id']['bioguide']}.jpg", f"photos-large/{p['id']['bioguide']}.jpg")
          for p in people], 8)


def money():
    for cycle in cycles():
        short = str(cycle)[2:]
        # Reports for a cycle keep arriving for months after its election, so the two newest are fetched again.
        again = cycle >= cycles()[1]
        get(f"https://www.fec.gov/files/bulk-downloads/{cycle}/weball{short}.zip", f"fec/weball{short}.zip", refresh=again, must=b"PK")
        get(f"https://www.fec.gov/files/bulk-downloads/{cycle}/cn{short}.zip", f"fec/cn{short}.zip", refresh=again, must=b"PK")


def cycles():
    """The FEC's two-year cycles shown, newest first: the one the sitting Congress ends in and the two before."""
    newest = years(seated())[2]
    return [newest, newest - 2, newest - 4]


def election_years():
    """General elections whose results the Clerk may have published: from 2020 to the one that seated this Congress."""
    return list(range(2020, years(seated())[1], 2))


def elections():
    # The Clerk publishes a general election's statistics some months into the Congress it seated.
    for year in election_years():
        get(f"https://clerk.house.gov/member_info/electionInfo/{year}/statistics{year}.pdf", f"elections/statistics{year}.pdf", must=b"%PDF")


def bills(keys):
    """keys: (congress, type, number) such as (119, "hr", 3978). Bill status XML from GPO's bulk data.

    A bill's status moves with every vote, so a copy saved before the last run of this script is fetched again.
    """
    stamp = os.path.join(CACHE, "fetched.json")
    since = os.path.getmtime(stamp) if os.path.exists(stamp) else 0
    stale = lambda path: os.path.exists(path) and os.path.getmtime(path) < since  # noqa: E731
    jobs = [(f"https://www.govinfo.gov/bulkdata/BILLSTATUS/{congress}/{kind}/BILLSTATUS-{congress}{kind}{number}.xml",
             f"bills/{congress}/{kind}{number}.xml", stale(os.path.join(CACHE, f"bills/{congress}/{kind}{number}.xml")))
            for congress, kind, number in keys]
    many(jobs, 6)
    print("bills", len(jobs), flush=True)


if __name__ == "__main__":
    members(); census(); photos(); money(); elections(); house_rolls(); senate_rolls()
    with open(os.path.join(CACHE, "fetched.json"), "w") as handle:
        json.dump({"fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, handle)
    print("done", flush=True)
