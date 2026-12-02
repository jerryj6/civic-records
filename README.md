# civic-records

[![Records Release](https://img.shields.io/github/v/release/jerryj6/civic-records?style=flat-square&label=Feed)](https://github.com/jerryj6/civic-records/releases/tag/records)
[![Daily Rebuild](https://img.shields.io/github/actions/workflow/status/jerryj6/civic-records/records.yml?style=flat-square&label=Daily%20Rebuild)](https://github.com/jerryj6/civic-records/actions/workflows/records.yml)
[![Watch](https://img.shields.io/github/actions/workflow/status/jerryj6/civic-records/watch.yml?style=flat-square&label=Watch)](https://github.com/jerryj6/civic-records/actions/workflows/watch.yml)

The records feed for the Civic app. Once a day GitHub rebuilds the app's database from the official publishers
(the House Clerk, the Senate, GPO, the Census Bureau, the FEC) and attaches it to this repository's `records` release.
Released apps download it from there. Nobody runs a server.

- `.github/workflows/records.yml` runs daily and on demand from the Actions tab: `data/fetch.py`, `data/build.py`,
  then `data/publish.py`, which refuses a database that fails its checks and leaves the last one in place.
- The app reads `https://github.com/jerryj6/civic-records/releases/download/records/manifest.json` and downloads the
  database that file names. Any host that serves the same two files at one address can replace this one.
- This repository has to stay public: a private repository's release files cannot be downloaded without a login.

`data/` is a copy of the `data/` scripts in the app's repository, where they are documented (`data/README.md`) and
where the database shipped inside the app is built. A change to the scripts there, in particular a new schema
`FORMAT`, has to be copied here too. `data/shipped.txt` lists the portraits the app ships with; members not on it
have their portraits carried in the database.

## When a build fails

Nothing reaches a phone: the last published records stay in place. A publisher turning the runner away is retried within
the run and again the next day from what was already downloaded.

`.github/workflows/watch.yml` checks the feed four times a day on its own schedule, apart from the job that builds it.
When the published records are 30 hours old it starts the records job itself, which covers a daily start GitHub
dropped. When they are two days old it opens one issue here, "The records feed is behind", assigned to the
repository's owner, and closes it when the feed is current again; the records job does the same at the end of each
run. Both rely on GitHub starting scheduled workflows in this repository: if it starts neither, nothing here can
say so, and only a check from outside GitHub would.

`publish.py` accepts a build that has lost up to 1% of a Congress's
roll calls or votes (a publisher withdrawing a roll call) with a warning on the run, and refuses a larger loss.
