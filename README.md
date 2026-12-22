# Starred repos, ranked

A daily-rebuilt page of the GitHub repos you've starred, minus the ones you own, the ones in your orgs, and the ones you've contributed to (a PR or commit you authored, found by GitHub search). Ranked by popularity, recent activity and how recently you starred them.

## Set up (about 2 minutes)
1. Make a new repo (for example `starred-index`) and push these files to it.
2. In the repo: Settings > Pages > Source: **GitHub Actions**.
3. Actions tab > "Rebuild starred index" > **Run workflow**. After that it rebuilds every morning.

The page URL shows in the run summary (usually `https://<you>.github.io/starred-index/`).
GitHub Pages on a private repo needs a paid GitHub plan; on a free plan the repo has to be public. Your stars are already public on your profile.

## Run it locally
    GITHUB_TOKEN=$(gh auth token) python3 build_index.py --out docs/index.html
    open docs/index.html

## Tweak the ranking
Weights and half-lives sit at the top of `build_index.py` (W_STARS, W_ACTIVITY, W_STARRED, ACTIVITY_HALF_LIFE, STARRED_HALF_LIFE).

## Where's the page?
It isn't committed: each run builds `site/index.html` and deploys it straight to GitHub Pages. The repo only keeps `history.json`, the daily star counts the run commits back so the page can show stars gained over the last 48 hours.
