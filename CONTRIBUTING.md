# Contributing to ani-tupi

Obrigado por contribuir! Antes de mexer no código, leia esta seção sobre a
**filosofia de fontes** — ela é o coração do projeto e guia praticamente todas
as decisões de design. Qualquer mudança precisa preservar os princípios abaixo.

Para regras de estilo, arquitetura em três camadas (commands → services →
plugins), configuração via Pydantic e workflow de release, veja
[`CLAUDE.md`](./CLAUDE.md).

---

## Filosofia de fontes (leia isto primeiro)

### O problema

Nem toda fonte é igual. Ao buscar um anime, cada scraper devolve o mesmo
episódio, mas com qualidades muito diferentes de entrega:

| Dimensão            | Fonte boa (ex.: `anitube`, `animesdigital`) | Fonte ruim (ex.: `animefire`, `animesonlinecc`) |
| ------------------- | ------------------------------------------- | ----------------------------------------------- |
| Velocidade do link  | Link direto, resolve rápido                 | Cadeia de resolução lenta (blogger → googlevideo) |
| Qualidade do vídeo  | HD                                          | Frequentemente SD                               |
| Legenda             | Melhor sincronização e tradução             | Pior ou ausente                                 |

**Decisão do autor:** priorizar as fontes boas sempre que possível. O usuário
prefere assistir num link rápido HD com boa legenda a esperar um stream SD lerdo.

### Por que nem sempre pegamos a melhor

Os sites estão numa corrida armamentista constante contra bots (nós). Quando a
defesa anti-bot de uma fonte boa aperta, ela para de responder e sobra o
"resto": candidatos `blogger` / `googlevideo`, que são lentos e SD. Por isso o
sistema **degrada com elegância** em vez de simplesmente falhar — mas sempre
tentando o melhor primeiro.

Foi por causa dessa corrida que candidatos `blogger` puros foram descartados em
alguns fluxos (ver commit `feat: rank-major source fallback + drop blogger
candidates`): quando só resta blogger, o custo/qualidade muitas vezes não
compensa.

### Como isso vive no código

Três mecanismos implementam essa filosofia. **Não quebre nenhum deles.**

**1. Ordem de prioridade das fontes** — `models/config.py` (`PluginSettings.priority_order`):

```python
priority_order = [
    "dattebayo", "sushianimes", "anitube", "animesdigital",
    "animefire", "goyabu", "animesonlinecc",
]
```

Primeiro = maior prioridade. Fontes melhores ficam no topo. Ordenação aplicada
via `services/repository/episode_repository.py::sort_by_priority`. Configurável por ambiente —
o usuário pode reordenar sem tocar em código.

**2. Fallback rank-major** — `services/anime/playback_service.py`:

Ao reproduzir, tentamos o candidato de **melhor qualidade (rank 0) de TODAS as
fontes** antes de descer para o próximo rank. Ou seja: HD de todas as fontes
primeiro, só depois SD. Isso prioriza qualidade em toda a lista antes de aceitar
um stream pior de qualquer fonte. Extração é lazy e cacheada por fonte.

**3. Visibilidade das fontes por título** — dedup em `services/repository.py`:

O usuário quer **ver quais fontes existem para o título buscado** para escolher o
anime com as melhores fontes (mais velocidade, melhor legenda, melhor
qualidade). A deduplicação por `normalize_title_for_dedup()` funde o mesmo anime
de várias fontes numa entrada só, exibindo a lista de fontes:

```
"Anime A Dublado [anitube, animesdigital, animefire]"
```

Assim dá para preferir uma entrada que tem `anitube`/`animesdigital` em vez de
uma que só tem `animefire`/`animesonlinecc`.

### Regra para qualquer PR

> Toda mudança no código deve manter: (a) fontes boas com prioridade,
> (b) fallback que tenta a melhor qualidade primeiro, (c) visibilidade de quais
> fontes cada título tem.

Se sua alteração afeta scraping, playback ou exibição de resultados, explique no
PR como esses três pontos foram preservados.

---

## Adicionando uma fonte nova

Antes de escrever código, leia `.agents/skills/web-scraping-method/SKILL.md`
(o método: recon, caminho mais barato, validação por conteúdo, anti-bot) e
`.agents/skills/ani-tupi-plugin/SKILL.md` (contratos deste repo, helpers, testes
offline e o teste de reprodução com mpv). Os dois são versionados junto do código.

Para fontes de anime, siga o [guia de implementação e testes em CLAUDE.md](./CLAUDE.md#add-a-new-scraper),
que contém o esqueleto do plugin e os contratos de retorno.

1. Crie `scrapers/plugins/novafonte.py` com `name = "novafonte"` e os métodos
   `search_anime`, `search_episodes` e `search_player_src`.
2. Exporte `load(register)` no módulo. Essa função deve chamar
   `load_plugin(NovaFonte, register)`, usando o helper de `scrapers.plugins.utils`,
   para instanciar e registrar a classe. Não faça requisições ao importar ou registrar.
3. A descoberta do arquivo é automática; o loader importa o módulo e chama
   `load(register)`. Ele não procura classes por protocolo. Não é necessário
   editar uma lista central, mas omitir `load` causa falha no carregamento.
4. Defina uma posição em `priority_order` quando justificada pela qualidade e
   velocidade reais. Isso não habilita a descoberta: fontes não desabilitadas e
   ausentes dessa lista já carregam após as priorizadas, em ordem alfabética.
5. Teste descoberta, registro e extração com o plugin real e HTTP/browser
   simulados. Depois verifique busca, episódios e reprodução na fonte real;
   registro bem-sucedido não comprova que o vídeo toca.

Fontes de mangá têm outro contrato: consulte `manga_scrapers/loader.py`
(`MangaScraperProtocol` e `load()` retornando uma instância).

---

## Comandos de desenvolvimento

### Artefatos locais

`openspec/` e arquivos `.coverage*` na raiz são artefatos locais já ignorados
pelo Git; mantenha-os fora de commits. `prototypes/` também é um artefato local
não versionado, mas não está no `.gitignore` — evite commitar seu conteúdo ou
remova-o quando não estiver em uso.

Branches remotas já mergeadas ou com PRs fechados podem ser podadas por quem
tem permissão no repositório remoto, depois de confirmar com
`gh pr list --state open` que nenhum PR aberto depende delas (por exemplo,
`git push origin --delete <branch>` e `git remote prune origin`). A opção
"Automatically delete head branches" do GitHub pode automatizar limpezas
futuras.

```bash
just check               # Lint, tipos, dependências e código morto
uv run --locked ruff format .  # Formata o código sem reescrever o lock
uv run --locked pytest         # Testes sem reescrever o lock
```

`just check` executa Ruff, Pyright, Deptry e Vulture. A CI roda os mesmos
checks antes dos testes.

### Testes em paralelo (pytest-xdist, opcional)

A suíte roda em um único processo na CI. Para medir/experimentar paralelismo
sem alterar dependências nem o lockfile:

```bash
just test-parallel   # uv run --locked --with pytest-xdist pytest -n auto
```

Medição local em 2026-12-15 (4 vCPU, 1984 testes, cobertura coletada), com três
execuções de cada modo:

| Modo | Tempo da suíte | Cobertura global | Cobertura `services/` |
| --- | --- | --- | --- |
| processo único | 33,2–34,0 s | 87,21% | 84,32% |
| `-n auto` | 21,2–22,1 s | 86,78–86,79% | 84,22–84,30% |

Os dois modos ficam acima dos gates (85% global, 80% em `services/`). Execuções
com `--dist load`, `loadfile` e `worksteal` passaram sem testes flaky ou
dependentes de ordem; sockets UNIX usam `tmp_path`, caches usam diretórios
temporários e cada worker tem seus próprios singletons. A diferença de cobertura
ficou abaixo de 0,5 ponto percentual.

A CI continua single-process porque adotar `-n auto` exige incluir
`pytest-xdist` nas dependências de desenvolvimento (`pyproject.toml`/`uv.lock`)
e alterar o workflow de testes, incluindo a combinação do relatório de cobertura.

### Benchmarks offline de desempenho

Para medir os caminhos quentes (carregamento de plugins, fan-out de busca, cache,
episódios e deduplicação) sem rede, Selenium, mpv ou AniList:

```bash
just perf-smoke
uv run --locked python scripts/perf_smoke.py --json
uv run --locked python scripts/perf_smoke.py --check
```

`--check` valida invariantes funcionais (por exemplo, Selenium não é importado ao
carregar os plugins), sem thresholds de tempo. Os tempos variam conforme a máquina
e servem para comparar execuções locais.

### Git hooks (prek)

O repositório usa [prek](https://github.com/j178/prek), o pre-commit em Rust já
presente nas dependências de desenvolvimento. Instale com `just hooks` (ou
`uv run --locked prek install`). O hook aplica `ruff --fix` e `ruff-format` no
commit e, no push, repete os checks da CI: `uv lock --check`, `ruff check`,
`ruff format --check`, Pyright, Deptry, Vulture, `py_compile` dos entry points e
plugins, smoke test de imports, `python main.py --help` e as duas rodadas de
`pytest` (cobertura total e o gate de 80% em `services/`).

Todos os hooks usam `uv run --locked`, então Ruff e demais ferramentas rodam na
mesma versão do lockfile e da CI — não há `rev` de espelho para manter.

Para rodar os hooks manualmente:

```bash
uv run --locked prek run --all-files                   # estágio pre-commit
uv run --locked prek run --all-files --stage pre-push  # paridade com a CI
```

Use sempre `uv`. Nunca edite `pyproject.toml` à mão para dependências — use
`uv add` / `uv remove`. Commits seguem Conventional Commits (`feat:`, `fix:`, …).

### `uv.lock`

O lockfile deve permanecer versionado e ser gerenciado pelo `uv`; não o edite
manualmente nem descarte suas alterações sem revisar o diff. `uv run` pode
atualizá-lo automaticamente quando divergir do `pyproject.toml`, então use
`uv run --locked ...` nos comandos locais. Se falhar, confira primeiro
`git diff -- uv.lock` e `uv lock --check`.

Ao alterar dependências, use `uv add`, `uv remove` ou
`uv lock --upgrade-package <pacote>` e inclua `pyproject.toml` e `uv.lock` no
mesmo commit. `uv lock --upgrade` atualiza dependências em geral; use apenas
quando essa atualização ampla for intencional.

O bump de versão do release também precisa atualizar a entrada do próprio projeto
no lockfile. O `build_command` do semantic-release faz isso com
`uv lock --upgrade-package "$PACKAGE_NAME"` e inclui `uv.lock` no commit de
versão. A CI valida o arquivo com `uv lock --check` e usa `UV_LOCKED=1` para
impedir atualizações implícitas durante os checks.
