# Swiss Cube Grid

A daily 3x3 grid puzzle about Swiss WCA speedcubers. Each square needs a cuber who matches
its row and column; obscure correct answers score more than famous ones.

## How it works

- `docs/index.html` is the whole website (one file, data included). GitHub Pages serves it.
- `scripts/build.py` downloads the latest Swiss results from the
  [wca-rest-api](https://github.com/robiningelbrecht/wca-rest-api) mirror of WCA data and rebuilds the page.
- `data/puzzles.json` is the list of daily grids. Past and current grids never change;
  future grids that no longer have enough answers are replaced, and new ones are added so
  there is always about a year ahead.
- `.github/workflows/update.yml` runs the build every Monday and commits the result.
  Run it by hand from the **Actions** tab → *Weekly data update* → *Run workflow*.

## Daily leaderboard (Supabase)

Players can add their result to a daily leaderboard. The score is never trusted from the
browser: the page sends the 9 picked cubers, and the database checks each pick against the
valid answers and calculates the score itself (`supabase/setup.sql`).

- `data/config.json` holds the Supabase project URL and **publishable** (public) key used by the page.
  Leave them empty to hide the leaderboard.
- The workflow uploads the valid answers and points for the next 3 weeks to the `answers` table.
  It needs two repository secrets: `SUPABASE_URL` and `SUPABASE_SECRET_KEY` (the project's
  **secret** key, never put it in config.json or the page).

## Edit the look or rules

Change `scripts/template.html` (the page) or the category list in `scripts/build.py`,
then run `python3 scripts/build.py` or trigger the workflow.

Results data © World Cube Association, https://www.worldcubeassociation.org/results
