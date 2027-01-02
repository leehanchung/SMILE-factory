# Install notes: Ask Han page

Copy `ask-han.md` to `ask-han/index.md` in the blog repo, matching `about/index.md` and `projects/index.md`. Do not edit the blog repo from this app.

1. In `_config.yml`, set the endpoint (any HTTPS URL ending in `/mcp`):
   `ask_han_mcp_url: https://<your-host>/mcp`
   If unset (or not `https://`), the page shows "Setup is unavailable" and no connection snippets. There is no placeholder endpoint.
2. Checked against the blog: `_layouts/page.html` exists and renders the title as the `<h1>`, so the page has no H1 of its own. Existing pages use `layout`, `title`, `seo_title`, `description`, `permalink` front matter, as this page does.
3. Nav links are hard-coded in `_includes/header.html`. Add one there if wanted.
4. Run `bundle exec jekyll build` and confirm the endpoint renders in all three config snippets.
5. The page states no price or SLA. `test_ask_han_page.py` guards this.

Server contract the page assumes: streamable HTTP MCP at `/mcp`; `start_run` returns a random `run_id`; `context`/`run_id` are optional on every tool; `feedback` and `get_more_tools` only record text; `ask_han` returns a private receipt; `check_answer` and `wait_for_answer` return `tip_url` only once answered; no tool spends money.

Run the checks: `python3 test_ask_han_page.py` from this directory.
