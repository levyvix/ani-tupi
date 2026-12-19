# 🎬 ani-tupi

Assista anime e leia mangá direto do terminal sem anúncios! Interface CLI em português brasileiro com integração AniList.

[![PyPI](https://img.shields.io/pypi/v/ani-tupi)](https://pypi.org/project/ani-tupi/)
[![Python](https://img.shields.io/pypi/pyversions/ani-tupi)](https://pypi.org/project/ani-tupi/)

> Estava cansado de anúncios, o ani-cli não tinha conteúdo em português brasileiro e não havia leitor de mangá decente no terminal, então criei esta ferramenta.

## 📺 Demo no YouTube
[![Demo](https://img.youtube.com/vi/eug6gKLTD3I/maxresdefault.jpg)](https://youtu.be/eug6gKLTD3I)

## 📋 Requisitos

- **Python 3.12+** (obrigatório)
- **mpv** (player de vídeo)
- **Zathura** (leitor de PDF para mangá - recomendado)
- **Chromium** (ou Google Chrome — necessário para os scrapers de mangá que usam Selenium)
- **git** (opcional — só necessário para clonar o repositório ou usar `install.sh`)

### Instalando dependências

#### Linux (Arch)
```bash
# Instalar dependências do sistema
sudo pacman -S python mpv zathura chromium git
```

#### Linux (Ubuntu/Debian)
```bash
# Instalar dependências do sistema
sudo apt install python3 mpv zathura chromium-browser git
```

#### Linux (Fedora)
```bash
# Instalar dependências do sistema
sudo dnf install python3 mpv zathura chromium git
```

#### macOS
```bash
# Instalar dependências do sistema
brew install python@3.12 mpv zathura chromium git
```

#### Windows
Recomendamos usar [Chocolatey](https://chocolatey.org/install):
```powershell
# Como administrador
choco install python mpv zathura googlechrome git
```

**Nota:** Zathura é primariamente para Linux. No Windows, o sistema detectará automaticamente outros leitores de PDF instalados (Adobe Reader, SumatraPDF, etc).

## 🚀 Instalação Rápida

### Via [PyPI](https://pypi.org/project/ani-tupi/) (Recomendado)

Instale o pacote Python com **uv** ou **pip** a partir do [PyPI](https://pypi.org/project/ani-tupi/). Você ainda precisa das [dependências de sistema](#-requisitos) (`mpv`, leitor de PDF, etc.) — elas não vêm com o pacote PyPI.

```bash
# Recomendado: instala ani-tupi e manga-tupi como ferramentas globais
uv tool install ani-tupi

# Alternativa: uv em um venv
uv venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
uv pip install ani-tupi

# Alternativa: pip (dentro de um venv)
pip install ani-tupi
```

Atualizar para a versão mais recente:

```bash
uv tool install --upgrade ani-tupi
# ou, dentro do venv:
uv pip install --upgrade ani-tupi
# ou: pip install --upgrade ani-tupi
```

### Via Homebrew (macOS e Linux)

```bash
brew tap levyvix/ani-tupi
brew install ani-tupi
```

Atualizar:

```bash
brew upgrade ani-tupi
```

> Requer `mpv` instalado: `brew install mpv`

### Instalação com Um Comando (Alternativa)

Script completo com clone do repositório — útil se você prefere o bootstrap automático ou está contribuindo com o código:

```bash
curl -sSL https://raw.githubusercontent.com/levyvix/ani-tupi/master/install.sh | bash
```

**O instalador faz automaticamente:**
- ✅ Detecta seu sistema (Linux, macOS, WSL)
- ✅ Verifica dependências (git, Python 3.12+)
- ✅ Instala UV se necessário
- ✅ Clona o repositório
- ✅ Instala ani-tupi como CLI global
- ✅ Configura o PATH automaticamente

**Requisitos do instalador:**
- `curl` - para baixar o script
- `git` - para clonar o repositório
- `Python 3.12+` - será detectado automaticamente

---

## ⚡ Primeiros Passos - Comandos Essenciais

Após instalar, estes são seus primeiros comandos:

```bash
# 1. Buscar e assistir anime
ani-tupi

# 2. Continuar último anime (salvo no histórico)
ani-tupi --continue-watching
ani-tupi -c

# Abrir a biblioteca sem esperar por verificações online
ani-tupi --local

# 3. Buscar anime específico
ani-tupi --query "dandadan"
ani-tupi -q "dandadan"

# 4. Configurar AniList (sincronização automática)
ani-tupi anilist auth      # Login (apenas uma vez)
ani-tupi anilist           # Navegar listas + trending

# 5. Ler mangá
manga-tupi

# 6. Modo debug (mostra logs detalhados)
ani-tupi --debug

# 7. Ajuda
ani-tupi --help
```

### Mais exemplos de uso da CLI

```bash
# Buscar um anime e abrir o seletor de episódios
ani-tupi -q "one piece"

# Buscar e ir direto para um episódio específico
ani-tupi -q "one piece" -e 1100

# Escolher uma temporada específica
ani-tupi -q "jujutsu kaisen" -S 2

# Ir direto para episódio de uma temporada específica
ani-tupi -q "jujutsu kaisen" -S 2 -e 5

# Continuar de onde parou
ani-tupi -c

# Continuar o último anime, mas trocar para outro episódio
ani-tupi -c -e 12

# Continuar o último anime, mas trocar de temporada
ani-tupi -c -S 2

# Sortear um anime da sua lista do AniList e reproduzir
ani-tupi --random
ani-tupi -r

# Listar fontes de anime disponíveis
ani-tupi --list-sources

# Limpar todo o cache
ani-tupi --clear-cache

# Limpar cache de um anime específico
ani-tupi --clear-cache "dandadan"

# Abrir o fluxo de mangá pelo comando principal
ani-tupi --manga
ani-tupi -m

# Ver versão local e comparar com a release remota
ani-tupi --version

# Verificar atualização pela CLI
ani-tupi update
```

### Monitor de episódios em lançamento

O monitor prepara episódios de animes que estão em `Watching` no AniList e
continuam com status `RELEASING`, além de animes finalizados recentemente
dentro do período de carência configurado em `airing.grace_period_days`
(padrão: 60 dias). A primeira execução também tenta baixar o backlog acima do
seu progresso atual. Os arquivos usam o destino configurado em
`ani-tupi config` → `AnimeDownloadSettings` (por padrão,
`~/.local/share/ani-tupi/anime`).

```bash
# Escolher e salvar a fonte de cada anime em lançamento
ani-tupi airing configure

# Instalar ou atualizar o timer systemd do usuário
ani-tupi airing install

# Executar uma verificação única, sem menus ou reprodução
ani-tupi airing run

# Consultar agendamento, última execução e fonte efetiva
ani-tupi airing status

# Remover somente as unidades do ani-tupi; arquivos e histórico permanecem
ani-tupi airing remove
```

O fluxo recomendado é executar primeiro `configure` para salvar a fonte de cada
anime e depois `install` para criar e ativar o timer do usuário. `configure`
não baixa episódios nem ativa o agendamento. `install` também não inicia um
download imediatamente: o primeiro ciclo acontece no próximo horário do
timer. Para executar uma verificação na hora, use `ani-tupi airing run`.

Tanto o comando manual quanto o timer comparam seu progresso no AniList com
o próximo episódio agendado. Se você já assistiu até o episódio 5 e o 6 ainda
vai ao ar, o anime fica fora da verificação e da barra de progresso. Se o
AniList não informar uma data futura válida, o monitor consulta as fontes
para evitar perder lançamentos.

Quando todos os episódios pendentes estão no catálogo local com arquivos válidos,
o monitor dispensa a consulta aos sites. Para os demais, usa primeiro as páginas
salvas e repete a busca por título quando faltam episódios. Cada player alternativo
só é consultado se a tentativa anterior falhar. O monitor consulta diretamente
as páginas de episódios, mesmo com o cache interativo ativo.

Em `ani-tupi config`, ajuste `airing_downloads.max_parallel_anime` (padrão 2)
e `airing_downloads.max_parallel_sources` (padrão 3 por anime). O limite de
downloads simultâneos também respeita `anime_download.max_parallel_downloads`.
Use 1 em ambos os campos do monitor para executar em sequência.

Quando o monitor baixa episódios novos, envia uma notificação desktop resumindo
os animes e episódios baixados usando `notify-send` (libnotify). A notificação é
silenciosa quando nada novo foi baixado e pode ser desativada em
`airing_downloads.notify_on_download`. Se `notify-send` ou a sessão gráfica não
estiverem disponíveis, o ciclo continua normalmente e apenas registra um aviso.
O ciclo agendado precisa da sessão gráfica acessível pelo `systemd --user`
(`DISPLAY`/`WAYLAND_DISPLAY` e o barramento de sessão).

`ani-tupi airing status` mostra a próxima execução, o último resultado do serviço,
falhas consecutivas recentes e o último ciclo registrado pelo aplicativo. Um
timer ativo pode chamar um executável que foi movido. Se o diagnóstico apontar
esse problema, rode `ani-tupi airing install` no ambiente atualizado. A presença
de uma credencial local não garante que o AniList ainda a aceite.

O intervalo padrão é de 30 minutos e pode ser alterado para um divisor de uma
hora (`1`, `2`, `3`, `4`, `5`, `6`, `10`, `12`, `15`, `20`, `30` ou `60`) pela
configuração do monitor. Resultados equivalentes são exibidos como um único
grupo de fontes, e a fonte configurada explicitamente tem prioridade
sobre a última fonte salva. Quando não há configuração explícita, o monitor
reaproveita a última fonte salva para aquele anime, se ela tiver título, fonte
e URL válidos; sem uma associação inequívoca, o episódio é ignorado e o motivo
aparece em `status`. Pré-download não altera o progresso nem o histórico do AniList.
Ao executar `airing run` no terminal, barras de progresso mostram os animes e os
episódios em andamento, com tempo estimado durante cada download.

Ao assistir, o ani-tupi procura primeiro um arquivo local completo e
compatível. Quando ele não existe ou não pode ser aberto, o app atualiza a
resolução online e mantém o fallback online existente. O agendamento usa
`systemd --user`, grava um serviço e um timer em
`~/.config/systemd/user` e usa `Persistent=true` para recuperar uma
execução perdida enquanto o gerenciador de usuário estiver disponível.
Consulte o diagnóstico com:

```bash
systemctl --user list-timers ani-tupi-airing-download.timer
journalctl --user -u ani-tupi-airing-download.service
```

Esta feature foi testada somente no Arch Linux. O backend atual depende de
`systemd --user`; outras distribuições e ambientes ainda não foram validados.

## ⚙️ Configurar pela CLI

Agora você pode configurar o `ani-tupi` sem editar `models/config.py`:

```bash
ani-tupi config
```

No menu `ani-tupi config`:
- cada categoria representa uma classe de settings (`AnilistSettings`, `CacheSettings`, etc.)
- você escolhe a chave com `valor atual + descrição` do que ela controla
- antes de editar, a CLI mostra a documentação daquela configuração
- você informa o novo valor e confirma salvamento
- as alterações são persistidas no usuário em `~/.config/ani-tupi/settings.json`

As alterações ficam em `~/.config/ani-tupi/settings.json` e substituem os valores
padrão da aplicação. Configure todas as opções pelo menu `ani-tupi config`.

Chaves antigas de cache/desempenho em `settings.json` são migradas
automaticamente na leitura e regravadas no formato canônico ao salvar:
`performance.search_cache_ttl` → `cache.search_cache_ttl_seconds`,
`performance.episodes_cache_ttl` → `cache.episodes_cache_ttl_seconds`,
`cache.video_url_cache_ttl_seconds` → `performance.video_url_cache_ttl_seconds`
e `cache.cache_max_size_bytes` → `performance.smart_cache_max_size_mb` (bytes
convertidos para MB). Campos sem efeito foram removidos do menu.

**💡 Dica para melhores resultados de busca:**
Tente usar o nome do anime em japonês ou romaji para maior precisão. Por exemplo:
- Em vez de "Attack on Titan", tente "Shingeki no Kyojin"
- Em vez de "My Hero Academia", tente "Boku no Hero Academia"
- Em vez de "Demon Slayer", tente "Kimetsu no Yaiba"
- Em vez de "Jujutsu Kaisen", mantenha como está (já é o título original)

---

### Busca e reprodução

Na inicialização normal, as verificações de atualização e as tentativas de
sincronização pendentes rodam em segundo plano. Se você fechar o programa,
o que ainda estiver na fila fica para a próxima abertura. A opção `--local`
abre a biblioteca sem iniciar essas tarefas. A confirmação após assistir
continua disponível.

A busca progressiva compartilha um limite de 30 segundos entre tentativas.
O app dá preferência à última fonte que reproduziu o título com sucesso.
Fontes com falhas perdem prioridade por cinco minutos e continuam disponíveis
como alternativas. Ajuste `performance.search_timeout_seconds`,
`performance.source_cooldown_seconds` e `performance.search_max_workers` em
`ani-tupi config`; o pool compartilhado padrão já é dimensionado para buscas
simultâneas.

O cache das listas de episódios separa as fontes e vale por 30 minutos.
Quando o AniList identifica a série como finalizada, a validade passa a 24 horas.
Para consultar sempre os sites, desative `cache.episodes_cache_enabled`.

Ao atingir 85% de um episódio online, o MPV com IPC permite preparar o link
seguinte na fonte atual. O link fica em memória por até cinco minutos.
Isso não baixa o episódio nem altera o progresso. Ajuste
`performance.prefetch_percent` ou desative `performance.prefetch_next_episode`.

### Atalhos Durante Reprodução

| Atalho | Ação |
|--------|------|
| `Shift+N` | Próximo episódio |
| `Shift+P` | Episódio anterior |
| `Shift+M` | Marcar como assistido e abrir menu |
| `Shift+R` | Recarregar o episódio atual |
| `Shift+F` | Trocar de fonte (próxima fonte do episódio) |
| `Shift+A` | Ativar auto-play |
| `Shift+T` | Alternar legendado/dublado (se disponível) |

---

## ✨ Features

### 🎬 Novos Episódios (AniList)
- Mostra animes com episódio novo e quanto você está atrasado
- Ordena por urgência e permite abrir para assistir direto
- Mantém títulos recém-finalizados por 60 dias

### 🏠 Biblioteca Local (Offline)
- Baixe episódios e organize por anime
- Suporta range de download (`5`, `1-12`, `5-`, `-12`)
- Paralelismo configurável para acelerar downloads
- Se uma URL falhar após as tentativas, tenta automaticamente o próximo candidato de fonte

Configure o diretório, paralelismo e formato em `ani-tupi config` → `AnimeDownloadSettings`.

---

## ✨ Integração com AniList (Recomendado!)

A integração com [AniList.co](https://anilist.co) permite sincronizar automaticamente seu progresso ao assistir anime e ler mangá.

### 📺 Anime
- 📈 **Trending** - Descubra os animes mais populares do momento
- 📺 **Watching** - Continue de onde parou (lista AniList)
- 📋 **Planning** - Veja animes que você planeja assistir
- ✅ **Completed** - Histórico de animes completos
- 🔄 **Sincronização automática** - Progresso atualiza no AniList após cada episódio
- 📝 **Adição automática à Watching** - Adiciona anime à sua lista ao começar a assistir

### 📚 Manga
- 📚 **Trending Manga** - Descubra os mangás mais populares do momento
- 📖 **Reading** - Acesse sua lista "Lendo" do AniList
- 🔄 **Sincronização de capítulos** - Atualiza progresso no AniList após confirmar leitura
- 📋 **Status unificados** - Veja animes e mangás juntos nas listas

### 💾 Recursos
- **Mapeamento inteligente** - Lembra do título correto para cada anime/mangá
- **Cache inteligente** - Carrega listas instantaneamente
- **Menu de conta** - Veja seu perfil e estatísticas

**Setup rápido:**
```bash
ani-tupi anilist auth      # Login (apenas uma vez)
ani-tupi anilist           # Navegar listas + trending
```

---

## 📖 Ler Mangá

Leia mangá do MangaDex direto do terminal com integração AniList!

**Comando:** `manga-tupi`

**Fluxo rápido:**
1. Abra `manga-tupi`
2. Digite nome do manga (fuzzy search automática)
3. Escolha capítulo
4. Leia no seu leitor PDF favorito
5. Progresso sincroniza automaticamente com AniList

**Leitores suportados:** Zathura (⭐ recomendado), Evince, Okular, MuPDF, macOS Preview, xdg-open

**Configuração:** use `ani-tupi config` → `MangaSettings` para escolher o leitor de PDF e
o diretório de saída.

---

### Troubleshooting

**Token expirou:**
```bash
ani-tupi anilist auth  # Faça login novamente
```

**Sincronização lenta:**
```bash
ani-tupi --debug  # Ver logs detalhados
```

---

### Modo Desenvolvimento

Se está desenvolvendo (sem instalação global):

```bash
uv run ani-tupi              # Executar
uv run main.py --debug       # Com debug
uv run main.py -q "naruto"   # Buscar direto
```

## 🔧 Para Desenvolvedores

### Comandos Úteis

```bash
# Instalar/Reinstalar CLI global (PyPI)
uv tool install --upgrade ani-tupi

# Instalar a partir do checkout local (desenvolvimento)
python3 install-cli.py
# ou: uv tool install --force .

# Desinstalar CLI global
uv tool uninstall ani-tupi

# Instalar dependências (desenvolvimento)
uv sync

# Adicionar nova dependência
uv add nome-do-pacote

# Adicionar dependência de desenvolvimento
uv add --dev nome-do-pacote

# Rodar benchmarks offline de performance (sem rede/Selenium/mpv)
just perf-smoke
uv run --locked python scripts/perf_smoke.py --json
```

### Publicação PyPI (mantenedores)

Secrets necessários no repositório GitHub:

| Secret | Uso |
|--------|-----|
| `TESTPYPI_API_TOKEN` | Upload para [TestPyPI](https://test.pypi.org) |
| `PYPI_API_TOKEN` | Upload para PyPI oficial (após validação) |

Variável de repositório:

| Variável | Valor | Efeito |
|----------|-------|--------|
| `PYPI_PUBLISH_ENABLED` | `true` | Habilita upload para PyPI no workflow de release |

Fluxo recomendado:

1. Criar token em [test.pypi.org](https://test.pypi.org/manage/account/token/) e salvar como `TESTPYPI_API_TOKEN`
2. Disparar **Actions → Publish TestPyPI** (`workflow_dispatch`) e confirmar instalação
3. Após validação, configurar `PYPI_API_TOKEN` e definir `PYPI_PUBLISH_ENABLED=true`

### Por que UV?

[UV](https://github.com/astral-sh/uv) é um gerenciador de pacotes Python extremamente rápido:
- ⚡ 10-100x mais rápido que pip
- 🔒 Lock file determinístico (`uv.lock`)
- 📦 Gerenciamento de venv automático
- 🌍 Multiplataforma (Linux, macOS, Windows)
- 🚀 Instalação zero-config

## 🐛 Problemas Conhecidos

### "FileNotFoundError" ao salvar histórico
Corrigido na versão 0.1.0+. Atualize para a versão mais recente.

### MPV não abre
Verifique se o mpv está instalado:
```bash
mpv --version
```

## 🤝 Contribuindo

Contribuições são bem-vindas! Abra uma issue ou pull request.

> 📖 **Antes de mexer no código, leia [`CONTRIBUTING.md`](./CONTRIBUTING.md)** —
> especialmente a seção **Filosofia de fontes**, que explica as decisões do autor
> sobre priorização de fontes (velocidade, qualidade HD e legenda) e as regras
> que todo PR deve preservar.

1. Fork o projeto
2. Crie uma branch para sua feature (`git checkout -b feature/MinhaFeature`)
3. Commit suas mudanças (`git commit -m 'Adiciona MinhaFeature'`)
4. Push para a branch (`git push origin feature/MinhaFeature`)
5. Abra um Pull Request

## 📄 Licença

GPL-3.0 - veja o arquivo [LICENSE](LICENSE) para detalhes.

## 🎓 Propósito Educacional

ani-tupi é uma ferramenta de terminal em Python para assistir anime e ler mangá. O projeto também serve como material de estudo de arquitetura de aplicações, web scraping, integração com APIs, interfaces de terminal, plugins e cache.

Esta descrição apresenta o propósito educacional do projeto. Ela não determina permissões de acesso, reprodução ou redistribuição de conteúdo de terceiros.

### Fontes e conteúdo de terceiros

As fontes e os conteúdos acessados são fornecidos por serviços de terceiros. Usuários devem respeitar os direitos dos titulares e os termos aplicáveis a cada serviço e conteúdo. Para dúvidas jurídicas específicas, procure orientação profissional qualificada.

## 🙏 Agradecimentos

- Comunidade anime brasileira
- Desenvolvedores do mpv
- Projeto ani-cli (inspiração)
- [Eduardo Nery](https://github.com/eduardonery1) — autor do projeto original [ani-tupi](https://github.com/eduardonery1/ani-tupi), do qual este fork é derivado
