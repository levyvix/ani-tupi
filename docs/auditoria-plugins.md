# Auditoria dos plugins de anime e mangá

17 de dezembro de 2026 · revisão `4e08337` · inclui a correção do [PR #276](https://github.com/levyvix/ani-tupi/pull/276).

Os carregadores descobriram e instanciaram **10 plugins de anime e 3 de mangá**. Oito fontes de anime reproduziram ao menos um episódio com o código atual. Uma fonte de mangá entregou páginas legíveis. Há cinco atualizações recomendadas e um bloqueio de acesso pendente de diagnóstico.

## Resultado após as correções

Revalidação em 17 de dezembro de 2026. As seções seguintes preservam o diagnóstico da revisão original.

| Fonte | Resultado ao vivo |
| --- | --- |
| MangaLivre | A busca retornou um resultado para Death Note e dois para One Piece. A obra One Piece listou 1.201 capítulos. O capítulo 1201 entregou 15 páginas distintas e a primeira imagem abriu com 1.522 × 2.200 pixels. |
| Mugiwaras | A API retornou dois resultados para Death Note e 12 para One Piece. Sete páginas de resultados trouxeram 1.201 capítulos distintos de One Piece e um spoiler, excluído da lista. **Leitura bloqueada**. O leitor exige verificação humana pelo Cloudflare Turnstile. A API de páginas respondeu 403 nos capítulos 1 e 1201 de One Piece e no capítulo 1 de Death Note. O formato e a ordem das imagens só foram testados com dados simulados. |
| AnRoll | Naruto Shippuden retornou os episódios de 1 a 500, sem lacunas ou duplicações. O mpv reproduziu o filler 57. |
| SushiAnimes e AniTube | As playlists de Death Note dublado no SushiAnimes e do vídeo 1042682 no AniTube responderam 200 com `#EXTM3U` em `cdn-sv01.maximaimg.online`. O mpv reproduziu os segmentos das duas fontes. A regra de Referer para esse servidor vale só para playlists HLS. |
| AnimesOnlineIO | O pedido HTTP com cabeçalhos de navegação de iframe resolveu o AniDrive sem navegador. A verificação da mídia após o redirecionamento aceitou uma URL para Death Note e duas para Frieren. O mpv reproduziu o primeiro episódio de cada obra. |
| Goyabu | O Cloudflare bloqueou as buscas por Naruto e Death Note via HTTP. A busca por Naruto também ficou bloqueada no navegador. O plugin permanece sem alteração. |

Cada reprodução acima usou o limite de oito segundos, com saída de vídeo inicializada, avanço do tempo e código de saída zero. As URLs assinadas expiram. O teste não confirma a disponibilidade futura dos servidores.

## Recomendações da auditoria original

### MangaLivre — corrigir o acesso aos atributos HTML

Em `manga_scrapers/plugins/mangalivre.py`, a busca por Death Note e One Piece descartou todos os resultados com `AttributeError`. O navegador devolve objetos BeautifulSoup. Neles, `link.attrib` e `img.attrib` retornaram `None`. O problema afeta a busca, a lista de capítulos e a leitura das páginas.

Usar `tag.get(...)` nas três etapas. Em uma cópia temporária, essa única mudança recuperou dois resultados para One Piece, 1.201 capítulos da [obra](https://mangalivre.blog/manga/one-piece/) e 15 páginas do capítulo 1201. A primeira imagem abriu com 1.522 × 2.200 pixels.

**Teste de regressão** — fornecer HTML real reduzido ao BeautifulSoup e verificar o título, o link do capítulo e a ordem das imagens, incluindo `data-src` e `src`.

### Mugiwaras — substituir a integração com o tema Madara

Em `manga_scrapers/plugins/mugiwaras.py`, as buscas por Death Note e One Piece retornaram zero resultados. O HTTP direto recebeu 403. No navegador do projeto, a [busca antiga](https://mugiwarasoficial.com/?s=One+Piece&post_type=wp-manga) abriu a página inicial em Next.js, sem `div.row.c-tabs-item__content`. O HTML renderizado continha links para `/catalogo` e `/manga/one-piece`.

Identificar a busca usada pelo catálogo atual e atualizar `search_manga`. Revalidar a listagem de capítulos e a extração de páginas antes de manter os seletores antigos. A busca interrompeu o fluxo, portanto essas duas etapas ainda não foram validadas.

**Teste de regressão** — distinguir a página inicial dos resultados da busca e confirmar que a obra selecionada oferece capítulos e imagens em ordem.

### AnRoll — incluir episódios marcados como filler

Em `scrapers/plugins/anroll.py`, o filtro `_belongs_to_anime` e o reconhecimento do número aceitam a rota `-episodio-`. A [página de Naruto Shippuden](https://anroll.cc/animes/naruto-shippuden/) continha 501 links para 500 números. O plugin retornou apenas 299. Os 201 números omitidos usam `-filler-`, incluindo o 57. O 280 tem dois links diferentes. Ao passar o link do 57 diretamente ao extrator, o mpv reproduziu 8 segundos.

Aceitar ambos os formatos para a mesma série e temporada, preservar a numeração original e deduplicar pelo número. Manter a proteção contra episódios de outras temporadas.

**Teste de regressão** — incluir os números 56, 57 e 58, as duas variantes de 280 e um link de outra temporada. Conferir que a lista real cobre de 1 a 500 sem duplicação.

### SushiAnimes — ajustar o Referer do vídeo HLS

Em [Death Note dublado, episódio 1](https://sushianimes.com.br/anime/death-note-dublado-371-1-season-1-episode), o plugin extraiu a playlist de `cdn-sv01.maximaimg.online`. Com a página do episódio como `Referer`, o servidor respondeu 403 e o mpv saiu com código 2. Com `https://api.anivideo.net/`, a resposta foi 200 com `#EXTM3U` e o mpv reproduziu 8 segundos. Sem `Referer`, a playlist também respondeu 200, mas a reprodução nessa condição não foi testada.

Revisar `utils/playback_hints.py` para tratar esse servidor HLS. Evitar uma regra geral para todo o SushiAnimes, pois Naruto dublado tocou com os parâmetros atuais em outro servidor.

**Teste de regressão** — exercitar o servidor afetado, o caso já funcional do AniTube no mesmo domínio e uma URL de outro domínio. Conferir a playlist e a reprodução dos segmentos.

### AnimesOnlineIO — rever a resolução do AniDrive

Em `scrapers/plugins/animesonlineio.py`, a busca e a listagem funcionaram. O embed do AniDrive respondeu 403 no [episódio 1 de Death Note](https://animesonline.io/33093/) e no [episódio 1 de Frieren](https://animesonline.io/45477/), tanto com a página do episódio quanto com a raiz do site como `Referer`.

Ao abrir a página no navegador do projeto e ler o iframe renderizado, o decodificador existente encontrou um link do Google Video para Death Note e dois para Frieren. O mpv saiu com código 2 ao testar o primeiro link de cada episódio. Os três URLs de mídia após o redirecionamento responderam 403 nas requisições parciais, tanto com o Referer do episódio quanto com o do AniDrive. **A causa final permanece em aberto.** Comparar a requisição de mídia feita pelo player com a URL e os cabeçalhos entregues ao mpv antes de adotar um fallback de navegador.

**Teste de regressão** — distinguir a recusa do embed da recusa do vídeo após o redirecionamento. Validar o avanço do vídeo em ambos os títulos antes de considerar a integração reparada.

## Bloqueio sem mudança de código confirmada

**Goyabu** — as buscas por Death Note e Naruto receberam HTTP 403 com desafio do Cloudflare. O navegador também permaneceu em “Just a moment…” na busca por Naruto. Não foi possível avaliar os seletores, as listas ou o player. Repetir o fluxo quando a busca estiver acessível antes de alterar o plugin.

## Resultados por plugin

| Plugin | Amostra e resultado com a revisão testada |
| --- | --- |
| `animefire` | Death Note e Frieren tocaram. A API separou Death Note em 26 e 11 episódios. |
| `animesdigital` | Death Note retornou 37 episódios e o primeiro tocou em 720p. |
| `animesonlinecc` | Death Note e Frieren tocaram. Em Death Note, um token do Blogger falhou e a alternativa funcionou. |
| `animesonlineio` | Death Note e Frieren listaram 37 e 28 episódios. A resolução do embed falhou nos dois. |
| `anitube` | Death Note e Frieren tocaram em 720p, por servidores diferentes. |
| `anroll` | Naruto Shippuden tocou, com 299 de 500 números na lista. Death Note não retornou resultados. |
| `dattebayo` | Death Note listou 37 episódios e o primeiro tocou em 720p. |
| `goyabu` | Duas buscas bloqueadas pelo Cloudflare. |
| `otakulogia` | Death Note listou 37 episódios e o primeiro tocou em 720p. |
| `sushianimes` | Naruto dublado tocou. Death Note dublado falhou com os cabeçalhos atuais. |
| `mangadex` | Berserk retornou 426 capítulos. O capítulo 386 trouxe 24 URLs distintas e a primeira imagem JPEG abriu com 1.304 × 733 pixels. |
| `mangalivre` | A busca descartou os cartões de Death Note e One Piece por erro de leitura dos atributos. |
| `mugiwaras` | As duas buscas retornaram listas vazias. O navegador mostrou o catálogo novo. |

## Como os resultados foram verificados

Os testes ao vivo usaram os carregadores reais, inclusive para fontes fora da seleção padrão. Para anime, a verificação percorreu busca, listagem, extração e reprodução do primeiro episódio no mpv por 8 segundos, com áudio e vídeo direcionados a saídas nulas. O critério de sucesso exigiu saída de vídeo inicializada, avanço do tempo e código 0. Para mangá, o teste verificou a lista de páginas e decodificou a primeira imagem com Pillow. A amostra não cobre todos os títulos, episódios, páginas ou redes.

A seleção ampliada passou com 236 testes e um aviso. Para repetir os testes após as correções, execute na raiz do projeto.

```bash
set -o pipefail
uv run --locked pytest -v tests/unit/test_*scraper.py \
  tests/test_sushianimes_scraper.py tests/unit/test_anitube_episode_ordering.py \
  tests/unit/scrapers tests/test_mangadex_network_errors.py \
  tests/test_manga_reading_flow.py tests/test_manga_search_and_source.py \
  tests/unit/test_plugin_manager.py tests/unit/test_manga_catalog_scrapers.py \
  tests/unit/test_playback_hints.py tests/unit/test_lazy_selenium_import.py \
  tests/test_h4_dedup_unification.py | tail -30
```

As verificações ao vivo foram executadas separadamente. URLs assinadas e tokens de sessão foram omitidos porque expiram. Na revisão original, os experimentos com o MangaLivre e os cabeçalhos de reprodução foram feitos fora do código versionado.
