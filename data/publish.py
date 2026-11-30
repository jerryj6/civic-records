#!/usr/bin/env python3
"""Package a built database as the update a released app downloads: the file, compressed, and a manifest naming it.

Usage: python3 data/publish.py built.sqlite out_dir [previous_manifest.json]

Refuses to package a database that is damaged or has lost more than a sliver of its records against the previous
manifest, so a bad day at a publisher cannot reach a phone. The app checks the same things again before it uses the file.
"""
import hashlib
import json
import os
import sqlite3
import sys
import zlib

# What the app can count on in every update, whatever the day's downloads looked like.
# The share of a Congress's roll calls or votes that may go missing between two builds: about 16 roll calls
# of 1,600. A withdrawn roll call is one; a failed download is hundreds.
SLACK = 0.01
# The most votes one roll call holds: every seat in the House.
ONE = 441
FLOOR = {"member": 530, "roll": 1000, "vote": 300000, "bill": 400, "zip": 30000}


def describe(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        sys.exit("the database fails sqlite's own check")
    meta = dict(db.execute("SELECT key, value FROM meta"))
    counts = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in FLOOR}
    # Roll calls and votes of each Congress on its own: beside a finished Congress, a new one's whole record is a sliver.
    each = {}
    for congress, rolls, votes in db.execute(
            "SELECT roll.congress, COUNT(DISTINCT roll.id), COUNT(vote.roll_id) FROM roll LEFT JOIN vote ON vote.roll_id = roll.id GROUP BY 1"):
        each[str(congress)] = dict(roll=rolls, vote=votes)
    db.close()
    return meta, counts, each


def lost(what, had, has):
    """Refuses a loss past SLACK, or past one roll call where a Congress's record is still short."""
    spare = max(had * SLACK, 1 if what.endswith("roll") else ONE)
    if has < had - spare:
        sys.exit(f"{what} went from {had} to {has} rows, more than a withdrawn roll call or {SLACK:.0%} lost")
    if has < had:
        print(f"::warning::{what} went from {had} to {has} rows; published, since a publisher can withdraw a roll call")


def main(built, out, previous=None):
    meta, counts, each = describe(built)
    for table, least in FLOOR.items():
        if counts[table] < least:
            sys.exit(f"{table} has {counts[table]} rows, fewer than the {least} every build has had")
    if previous and os.path.exists(previous):
        with open(previous) as handle:
            before = json.load(handle)
        if before.get("format") == int(meta["format"]):
            if meta["fetched"] <= before["fetched"]:
                sys.exit(f"this build ({meta['fetched']}) is not newer than the published one ({before['fetched']})")
            # Roll calls and votes are only ever added to a Congress's record. The records hold two Congresses, so
            # the counts fall once, when a new one is seated and the oldest is let go.
            # A publisher does now and then withdraw or renumber a roll call, and refusing that forever would stop
            # every later update. A loss within SLACK is published and said out loud; a larger one is a broken
            # download and is refused.
            # Each Congress is held to its own earlier count, so a new Congress losing its first weeks is not hidden
            # by the finished one's 1,600 roll calls. A Congress let go at a turnover is not in this build and not
            # compared. A manifest from before the counts were kept apart is compared on the totals.
            if "congresses" in before:
                for congress, had in before["congresses"].items():
                    for table in ("roll", "vote") if int(congress) >= int(meta["congress"]) - 1 else ():
                        lost(f"{congress}th Congress {table}", had[table], each.get(congress, {}).get(table, 0))
            elif before.get("congress") in (None, int(meta["congress"])):
                for table in ("roll", "vote"):
                    lost(table, before["counts"].get(table, 0), counts[table])
    with open(built, "rb") as handle:
        raw = handle.read()
    # Raw DEFLATE, which iOS inflates without a third-party library.
    squeezer = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = squeezer.compress(raw) + squeezer.flush()
    name = "civic-" + "".join(c for c in meta["fetched"] if c.isdigit()) + ".sqlite.deflate"
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, name), "wb") as handle:
        handle.write(packed)
    manifest = dict(format=int(meta["format"]), congress=int(meta["congress"]), fetched=meta["fetched"], file=name, bytes=len(packed), size=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(), counts=counts, congresses=each)
    with open(os.path.join(out, "manifest.json"), "w") as handle:
        json.dump(manifest, handle, indent=1)
    print(json.dumps(manifest, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:4])
