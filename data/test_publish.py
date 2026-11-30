#!/usr/bin/env python3
"""What publish.py lets through and what it refuses. Run: python3 data/test_publish.py"""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest

import publish

publish.FLOOR = {table: 0 for table in publish.FLOOR}


class Publishing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def build(self, rolls, sitting=120, fetched="2027-02-02T09:40:00Z", voters=430):
        """A database with `rolls[congress]` roll calls in each Congress, every one with `voters` votes."""
        path = tempfile.mktemp(suffix=".sqlite", dir=self.dir.name)
        db = sqlite3.connect(path)
        db.executescript(
            "CREATE TABLE meta (key TEXT, value TEXT); CREATE TABLE member (id TEXT); CREATE TABLE bill (id TEXT);"
            "CREATE TABLE zip (zip TEXT); CREATE TABLE roll (id TEXT, congress INTEGER);"
            "CREATE TABLE vote (roll_id TEXT, member_id TEXT);")
        db.executemany("INSERT INTO meta VALUES (?, ?)", dict(format="7", congress=str(sitting), fetched=fetched).items())
        for congress, count in rolls.items():
            for number in range(count):
                db.execute("INSERT INTO roll VALUES (?, ?)", (f"{congress}-{number}", congress))
                db.executemany("INSERT INTO vote VALUES (?, ?)", [(f"{congress}-{number}", str(m)) for m in range(voters)])
        db.commit()
        db.close()
        return path

    def publish(self, built, before=None):
        """The manifest publish.py writes, the warnings it printed, and its refusal if it refused."""
        previous = None
        if before is not None:
            previous = os.path.join(self.dir.name, "before.json")
            with open(previous, "w") as handle:
                json.dump(before, handle)
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                publish.main(built, os.path.join(self.dir.name, "out"), previous)
        except SystemExit as refusal:
            return None, said.getvalue(), str(refusal)
        with open(os.path.join(self.dir.name, "out", "manifest.json")) as handle:
            return json.load(handle), said.getvalue(), ""

    def before(self, rolls, sitting=120, voters=430, **changes):
        manifest, _, _ = self.publish(self.build(rolls, sitting, fetched="2027-02-01T09:40:00Z", voters=voters))
        manifest.update(changes)
        return manifest

    def test_the_manifest_counts_each_congress(self):
        manifest, _, _ = self.publish(self.build({119: 30, 120: 4}))
        self.assertEqual(manifest["congresses"], {"119": dict(roll=30, vote=12900), "120": dict(roll=4, vote=1720)})

    def test_a_growing_record_is_published_quietly(self):
        manifest, said, _ = self.publish(self.build({119: 30, 120: 5}), self.before({119: 30, 120: 4}))
        self.assertIsNotNone(manifest)
        self.assertNotIn("::warning::", said)

    def test_one_withdrawn_roll_call_is_published_with_a_warning(self):
        manifest, said, _ = self.publish(self.build({119: 30, 120: 3}), self.before({119: 30, 120: 4}))
        self.assertIsNotNone(manifest)
        self.assertIn("::warning::120th Congress roll went from 4 to 3", said)

    def test_a_new_congress_losing_its_record_is_refused_beside_a_full_old_one(self):
        # 12 of 1,612 roll calls is under SLACK of the total, and all of the 120th's.
        before = self.before({119: 1600, 120: 12}, voters=1)
        manifest, _, refusal = self.publish(self.build({119: 1600}, voters=1), before)
        self.assertIsNone(manifest)
        self.assertIn("120th Congress roll went from 12 to 0", refusal)

    def test_two_lost_roll_calls_of_a_short_record_are_refused(self):
        manifest, _, refusal = self.publish(self.build({119: 30, 120: 2}), self.before({119: 30, 120: 4}))
        self.assertIsNone(manifest)
        self.assertIn("120th Congress roll went from 4 to 2", refusal)

    def test_a_loss_within_slack_of_a_long_record_is_published_and_past_it_refused(self):
        before = self.before({120: 1600}, voters=1)
        manifest, said, _ = self.publish(self.build({120: 1584}, voters=1), before)
        self.assertIsNotNone(manifest)
        self.assertIn("::warning::", said)
        manifest, _, refusal = self.publish(self.build({120: 1583}, voters=1), before)
        self.assertIsNone(manifest)
        self.assertIn("120th Congress roll went from 1600 to 1583", refusal)

    def test_lost_votes_are_refused_when_the_roll_calls_are_all_there(self):
        before = self.before({120: 10})
        manifest, _, refusal = self.publish(self.build({120: 10}, voters=300), before)
        self.assertIsNone(manifest)
        self.assertIn("120th Congress vote went from 4300 to 3000", refusal)

    def test_a_congress_let_go_at_a_turnover_is_not_compared(self):
        before = self.before({118: 40, 119: 30}, sitting=119)
        manifest, said, _ = self.publish(self.build({119: 30, 120: 1}), before)
        self.assertIsNotNone(manifest)
        self.assertNotIn("::warning::", said)

    def test_the_congress_before_the_sitting_one_is_still_held_to_its_count(self):
        manifest, _, refusal = self.publish(self.build({120: 4}), self.before({119: 30, 120: 4}))
        self.assertIsNone(manifest)
        self.assertIn("119th Congress roll went from 30 to 0", refusal)

    def test_a_manifest_from_before_the_split_is_compared_on_totals(self):
        before = self.before({119: 30, 120: 4})
        del before["congresses"]
        manifest, _, refusal = self.publish(self.build({119: 30}), before)
        self.assertIsNone(manifest)
        self.assertIn("roll went from 34 to 30", refusal)

    def test_a_build_that_is_not_newer_is_refused(self):
        before = self.before({120: 4}, fetched="2027-02-02T09:40:00Z")
        manifest, _, refusal = self.publish(self.build({120: 4}), before)
        self.assertIsNone(manifest)
        self.assertIn("not newer", refusal)


if __name__ == "__main__":
    unittest.main()
