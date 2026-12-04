# Jr. B Tier I Lacrosse Stats

A free public stats page for Alberta Jr. B Tier I box lacrosse: every division, every season since 2009.
It has leader boards (points, goals, assists, games played, penalty minutes, points per game, save %, GAA),
full player and goalie lists, and filters for season (or all-time), team, and regular season / playoffs / combined.

## How it works

- `docs/index.html` is the website. GitHub Pages publishes the `docs` folder.
- `docs/data/*.json` holds the stats.
- `scraper/scrape.py` pulls the stats from the league's stats pages (SportzSoft, the source behind
  rockymountainlax.com). It uses standard-library Python only.
- `.github/workflows/update-stats.yml` runs the scraper on GitHub's servers:
  - every day, May to August, at 5 am Calgary time
  - on the 1st of every month all year
  - any time you press **Actions → Update stats → Run workflow**
- If the league site is down or returns nothing, the previous stats are kept and never wiped.
- `scraper/teams.json` joins team names that changed over the years, such as "J Mounties" to "Mounties". Edit it to add or undo a join.

## Known limits

- Exhibition and Provincials games are not included.
- No seasons were played in 2020–21.
- Some older seasons are incomplete on the league site itself, for example the 2009 playoffs and the 2012 Mounties playoff assists.
- All-time totals join a player's seasons by name, so spelling changes split a career and two players with the same name merge.
- Save % and GAA need shots and minutes, which the oldest seasons don't have.
