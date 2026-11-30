# civic-records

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
