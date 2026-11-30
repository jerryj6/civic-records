"""Read the Clerk of the House "Statistics of the Congressional Election" PDFs into contests.

Each PDF lists, state by state, every nominee for Senator, Representative, Delegate and Resident
Commissioner with the certified vote. A contest is (year, state, office, district) with its candidates.
"""
import re

import pymupdf

STATES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA", "COLORADO": "CO",
    "CONNECTICUT": "CT", "DELAWARE": "DE", "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID",
    "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS", "KENTUCKY": "KY", "LOUISIANA": "LA",
    "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN",
    "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV",
    "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY", "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR", "PENNSYLVANIA": "PA",
    "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX",
    "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA", "WEST VIRGINIA": "WV",
    "WISCONSIN": "WI", "WYOMING": "WY", "AMERICAN SAMOA": "AS", "DISTRICT OF COLUMBIA": "DC", "GUAM": "GU",
    "NORTHERN MARIANA ISLANDS": "MP", "COMMONWEALTH OF THE NORTHERN MARIANA ISLANDS": "MP",
    "PUERTO RICO": "PR", "COMMONWEALTH OF PUERTO RICO": "PR", "VIRGIN ISLANDS": "VI",
}
SKIP = re.compile(r"\d|^(Total|Under Votes|Over Votes|Blank|Blanks|Continuing Ballots|Exhausted Ballots?|Void|Spoiled)\b")
# States whose report prints a cross-endorsed nominee's votes one party line at a time.
FUSION = {"NY", "CT"}
# Ranked-choice states whose report prints only each candidate's first-choice count, from the year they began.
FIRST_CHOICES = {"AK": 2022}
UNNAMED = re.compile(r"^(write|scatter)", re.I)
NUMBER = re.compile(r"^\d{1,3}(,\d{3})*$")


def lines(page):
    """Each printed line as (words, noted). A footnote mark set in small type against a vote count is
    removed from the number, and `noted` says the line carried one."""
    marks = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if span["size"] < 6 and span["text"].strip().isdigit():
                    marks.append((span["bbox"], span["text"].strip()))
    rows = {}
    for x0, y0, _, y1, word, *_ in page.get_text("words"):
        noted = False
        for (mx0, my0, _, my1), mark in marks:
            if abs(mx0 - x0) < 1 and my0 >= y0 - 1 and my1 <= y1 + 1 and word.startswith(mark) and len(word) > len(mark):
                word, noted = word[len(mark):], True
                break
        rows.setdefault(round(y1 / 3), []).append((x0, word, noted))
    for key in sorted(rows):
        row = sorted(rows[key])
        yield [word for _, word, _ in row], any(noted for _, _, noted in row)


def contests(path, year):
    found, state, office, district, live, special, contest = {}, None, None, 0, False, "", 0
    document = pymupdf.open(path)
    for index, page in enumerate(document):
        for words, noted in lines(page):
            text = " ".join(words)
            heading = text.replace("—Continued", "").strip()
            if heading in STATES:
                if STATES[heading] != state:
                    office, live = None, False
                state = STATES[heading]
                continue
            if text.startswith("FOR "):
                special = ""
                contest += 1
                if "SENATOR" in text:
                    office, district, live = "S", 0, True
                elif "REPRESENTATIVE" in text or "DELEGATE" in text or "RESIDENT COMMISSIONER" in text:
                    office, district, live = "H", 0, True
                else:
                    office, live = None, False
                if "UNEXPIRED" in text or "SPECIAL" in text:
                    special = "special"
                continue
            if text.startswith("Recapitulation"):
                live = False
            if text.upper().startswith("(FOR") and "TERM" in text.upper():
                # One heading can cover two seats: "(For unexpired term ...)" then "(For full term ...)".
                special = "special" if "UNEXPIRED" in text.upper() else ""
                contest += 1
                continue
            if not (live and state and office):
                continue
            match = re.match(r"^(\d{1,2})\.$", words[0])
            if match and office == "H":
                district = int(match.group(1))
                words = words[1:]
            if len(words) < 2 or not NUMBER.match(words[-1]):
                continue
            label = re.sub(r"[\s.]*\.{3,}[\s.]*", " ", " ".join(words[:-1])).strip(" .")
            if not label:
                continue
            name, _, party = label.rpartition(", ")
            if not name:
                name, party = label, ""
            if party in ("Jr.", "Sr.", "II", "III", "IV"):
                name, party = label, ""
            if SKIP.search(name):
                continue
            # Two Senate seats on one ballot (a regular and a special election) are separate contests.
            key = (year, state, office, district, special, contest if office == "S" else 0)
            unnamed = bool(UNNAMED.match(name))
            if state in FUSION and not unnamed and (not party or " " not in name):
                # A nominee's other party lines ("Working Families", "Conservative") are printed under the
                # nominee, each with its own count. They are that nominee's votes, not another candidate.
                held = found.get(key, {}).get("candidates")
                if held and not UNNAMED.match(held[-1]["name"]):
                    held[-1]["votes"] += int(words[-1].replace(",", ""))
                continue
            if " " not in name and not unnamed:
                continue
            entry = found.setdefault(key, {"page": index + 1, "candidates": [], "round": "", "date": ""})
            entry["candidates"].append({"name": name, "party": party, "votes": int(words[-1].replace(",", "")), "noted": noted})
    for key, entry in found.items():
        if year >= FIRST_CHOICES.get(key[1], year + 1):
            # The winner is decided in a later round the report leaves out, so these are not the final count.
            entry["round"] = "first choices"
        finalists = [c for c in entry["candidates"] if c["noted"]]
        # Georgia and Louisiana print the runoff totals, footnoted, beside the first-round losers.
        # A result is one election: keep the runoff's finalists and say it was a runoff.
        if len(finalists) >= 2:
            # The footnote that explains the mark can fall on the next page.
            nearby = " ".join(document[n].get_text() for n in range(entry["page"] - 1, min(entry["page"] + 1, len(document)))).replace("\n", " ")
            when = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4}), runoff", nearby)
            entry["candidates"] = finalists
            entry["round"] = "runoff" if "runoff" in nearby.lower() else "final round"
            entry["date"] = when.group(1) if when else ""
    return found


if __name__ == "__main__":
    import sys
    for year in (2020, 2022, 2024):
        result = contests(f"{sys.argv[1]}/elections/statistics{year}.pdf", year)
        house = [k for k in result if k[2] == "H"]
        print(year, "house", len(house), "senate", len([k for k in result if k[2] == "S"]))
        if year == 2024:
            for key in [k for k in result if k[1] in ("MD", "AK", "LA", "NE") ][:14]:
                print(key, result[key])
