## O que muda

Duas skills versionadas no repositório, para que quem for adicionar/consertar um plugin tenha o método à mão — inclusive os agentes de código:

- `.agents/skills/web-scraping-method/` — o método completo: contrato de coleta, escada de extração (API → JSON embutido → curl_cffi → sessão de browser → rede → automação → proxy), recon de 5 minutos, "200 pode estar errado", parsing, paginação/cobertura, anti-bot (Cloudflare, Akamai, DataDome, HUMAN, Imperva, AWS WAF), pipeline e entrega. Inclui scripts executáveis e template de relatório.
- `.agents/skills/ani-tupi-plugin/` — a camada deste repo: contrato de `scrapers/plugins` e `manga_scrapers`, mapa de helpers (`http_get_with_retry`, `store_player_source`, `bounded_timeout`, `SeleniumWebDriver`…), regras de deadline/threads, testes offline, falhas recorrentes e o **teste obrigatório de playback com mpv** (PASS = mpv abre e decodifica, não 200).

## Como cada harness enxerga

| Harness | Caminho |
|---|---|
| OpenCode | `.agents/skills/<id>/SKILL.md` (nativo) |
| Claude Code | `.claude/skills/<id>` → symlink para `.agents/skills/<id>` |
| Codex / Cursor / Zed / outros que leem `AGENTS.md` | ponteiro em `CLAUDE.md` (o repo já usa `AGENTS.md -> CLAUDE.md`) |
| Cursor (rules) | `.cursor/rules/scraper-method.mdc` |
| GitHub Copilot | `.github/copilot-instructions.md` |
| Gemini CLI | `GEMINI.md -> CLAUDE.md` |

`CONTRIBUTING.md` e a seção **Add a New Scraper** do `CLAUDE.md` apontam para as duas skills antes de qualquer código.

## Ajuste no `.gitignore`

`.claude/` e `.cursor/` eram ignorados por inteiro ("local only"). Agora só os filhos diretos ficam locais; `rules/` e `skills/` são versionados. Configuração pessoal continua fora do git.

## Validação

- Frontmatter YAML válido nas duas skills; `description` presente (discovery).
- Todos os links internos (`references/`, `scripts/`, `assets/`) resolvem.
- Symlinks de `.claude/skills/*` e `GEMINI.md` resolvem para os arquivos reais (`readlink -f`).
- Nenhuma mudança em código de produção; nenhuma dependência nova.
- `fetch_html` e `wait_for_media_url` são citados como PRs #187/#188, com a ressalva "se ainda não estiver no seu checkout, implemente o mesmo padrão localmente".

Parte do contexto de #185 (método) — não fecha a issue.
