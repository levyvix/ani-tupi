# Source and scope

## Provenance

- **Article:** "Web scraping com agentes", Gabriel Greco (data engineer), 16 min read, published 2026-12-08.
- **URL:** https://x.com/greco_dev/status/2130442939298120023
- **Course referenced by the article:** https://learn.gabrielgreco.com/curso-de-web-scraping (150 lessons on extraction alone; the article is a summary).

This skill is an English adaptation plus operational scaffolding, vendored into the ani-tupi repository so plugin authors and their agents share one method. It is self-contained: no file here depends on the machine that wrote it. The article's claims, tables, thresholds and field notes were kept; the wording, structure, checklists, scripts and report template were added here. The code in `scripts/` is a translation and hardening of the article's examples — it ran against `quotes.toscrape.com` on 2026-12-09, but every number and vendor note in the references is the author's, measured on his targets, and should be re-validated on yours.

## What changed from the article

| Change | Why |
|---|---|
| English, agent-directed | Keeps the original's imperative voice and works across agent harnesses. |
| Split into `references/` | Progressive disclosure: the main file stays short, details load on demand. |
| Added `references/checklists.md` | Turns the method into something you can tick during a run. |
| Added `assets/completion-report.md` | The five closing items as a fillable artifact. |
| Added `scripts/test_classify.py` | Pins the save/retry/abort decision, which is the costliest part to get wrong. |
| Scripts hardened | Retry-After parsing guarded, challenge detection kept, Chrome → Chromium fallback added. |

## Scope and legality

The method is for data the user is entitled to collect. Before collecting, settle with the user: what the data is used for, whether personal data is involved and on what basis, and whether the source's terms or a licence restrict it.

- Read `robots.txt` during recon (the article's step 1) and respect it where it applies to the user's use.
- Prefer official APIs and exports over scraping; they are also the cheapest path.
- Never automate account actions — login, signup, purchase — or a human-verification drag.
- Never move, store or report personal data the user did not ask for and cannot justify.
- Anti-bot evasion here is for accessing public data the user is allowed to see. It is not a licence to bypass paywalls, authentication or access controls on private data.
- The `Disallow` lines read during recon are a reconnaissance signal, not permission to ignore the file.

If the user's target is a private area, a paid wall, or personal data without a stated basis, stop and ask before writing code.
