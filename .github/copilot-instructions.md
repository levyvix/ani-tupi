# Copilot instructions

Before adding, fixing or reviewing a scraper plugin, read:

- `.agents/skills/web-scraping-method/SKILL.md` — the extraction method: cheapest
  path first, validate by content (a 200 is not success), anti-bot triage, coverage.
- `.agents/skills/ani-tupi-plugin/SKILL.md` — this repository's plugin contract,
  shared helpers (`http_get_with_retry`, `store_player_source`, search deadlines),
  offline tests, and the mandatory mpv playback check.

Non-negotiables: HTTP before Selenium; never swallow `SearchDeadlineExceeded`;
`search_player_src` appends with `store_player_source`; unit tests never touch the
network; a source is only "working" after a real search → episode → mpv playback.
