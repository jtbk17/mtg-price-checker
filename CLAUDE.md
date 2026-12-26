# Working on this repo

- `main` is live: the jobs, the dashboard and the Telegram bot all run whatever is on it.
- Work on a branch. Push it, wait for the Smoke tests, and only once the owner says so put it live with `bash .github/go-live.sh`, which refuses if the tests haven't passed for that commit.
- `google_apps_script.js` is pasted into Google by hand. Raise `VERSION` with every change, and get the new version deployed before code that needs it goes live.
- In that script, write to the sheets only through `setCells`, `addLines`, `removeLines` or `inv.add`/`addAll`. They note each write first, so a change cut short can be taken back. A new kind of change needs a case in `test_crashes.js`.
- The repo and its logs are public: no buyers' names, emails or secrets in either.
