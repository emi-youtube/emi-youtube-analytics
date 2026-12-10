# CLAUDE.md — Emi YouTube Analytics

Contexto permanente do projeto. Leia antes de qualquer tarefa.

---

## 1. O que é

Plataforma que ajuda **pequenas e médias empresas** a entender como o público reage aos seus vídeos publicitários no YouTube. O sistema coleta comentários de vídeos de campanha, classifica o sentimento de cada um (positivo/negativo/neutro) com um modelo próprio, agrupa temas recorrentes e apresenta tudo num dashboard.

É um **TCC de Ciência da Computação (UNIP)**, 4 integrantes, com documento acadêmico em `docs/`. Decisões técnicas precisam ser defensáveis em banca, não só funcionar.

**Escopo por execução:** 500 a 5.000 comentários. Não otimize para escala além disso.

---

## 2. Stack — decisões travadas

Não sugira trocar. Cada uma tem justificativa registrada no documento acadêmico.

| Camada | Tecnologia | Por quê |
|---|---|---|
| Frontend | **Angular** + SSR (Angular Universal) | decisão da equipe |
| Backend + workers | **Python / FastAPI** | compatibilidade nativa com `transformers` (BERTimbau) |
| Banco | **PostgreSQL** via Supabase (só como Postgres gerenciado) | camada gratuita permanente |
| Fila de jobs | **tabela `jobs` no próprio Postgres** | evita serviço de fila pago |
| Classificação | **BERTimbau** fine-tuned, rodando **local** | sem custo por token, sem enviar dados a terceiros |
| Tópicos | **TF-IDF + NMF** (`scikit-learn`), semente fixa, **stopwords de marca por execução** | sem 2º modelo neural na memória; TF-IDF não sabe o que é sentimento, então não agrupa por ele |
| Treino | Google Colab (GPU T4 gratuita) | offline, sob demanda |
| Hospedagem | Vercel (front) + Azure for Students (back) | créditos acadêmicos |

**Supabase é usado APENAS como Postgres.** Não use Supabase Auth, RLS, Realtime nem o SDK no frontend. O Angular só conversa com o FastAPI; o FastAPI conversa com o banco.

---

## 3. Estrutura do repositório

```
backend/           FastAPI: API REST, autenticação, workers
frontend/          Angular SSR
ml/                pipeline de IA (exportação, rotulagem, treino, avaliação)
preprocessamento/  pacote compartilhado: preparar_texto (layout src/, stdlib pura)
lexico/            pacote compartilhado: SentiLex + soma de polaridade (idem)
```

O documento acadêmico (TC2) e os diagramas ficam fora do repositório.

O `ml/` produz o modelo; o `backend/` o consome. **Não misture:** nada de `ml/` importa de `backend/` e vice-versa — a comunicação é por artefato (arquivo de modelo + `model_card.json`).

**Exceção por desenho, não por quebra de regra:** o que os dois lados precisam executar **de forma idêntica** mora num pacote próprio na raiz, que ambos importam (layout `src/`, stdlib pura, instalado com `pip install -e` nos dois ambientes). São dois:

- **`preprocessamento/`** — `preparar_texto`. Se treino e inferência pré-processassem diferente, o modelo receberia em produção um texto que nunca viu no treino.
- **`lexico/`** — a soma de polaridade sobre o SentiLex. Ela é ao mesmo tempo a linha de base do Capítulo 5 (rodada pelo `ml/`) e a primeira implementação do worker de inferência, enquanto o BERTimbau oficial não existe. Duas cópias divergiriam, e o piso publicado deixaria de descrever o que a PME vê no painel. Nasceu em `ml/lexico/sentilex.py` e mudou de casa quando o worker passou a precisar dela; em `ml/lexico/` ficou o que é experimento.

O critério para criar um terceiro: código que as duas metades têm de executar igual, e cuja divergência seria silenciosa. Não é atalho para compartilhar utilitário.

**Quem vê qual texto:** o pré-processamento existe por limitação do tokenizer do BERTimbau (não tem nenhum emoji no vocabulário). Por isso ele se aplica **só na entrada do BERTimbau** — no treino e no worker de inferência. Avaliadores humanos e a Gemini leem o texto **original**. O banco guarda o original; o texto pré-processado é derivado, nunca canônico.

---

## 4. Modelo de dados (12 tabelas de domínio + infraestrutura)

```
EMPRESAS(id_empresa PK, nome, criada_em)                       -- unidade de isolamento (ADR-011)
USUARIOS(id_usuario PK, id_empresa FK, nome, email UK, senha_hash, papel CK, papel_empresa CK, criado_em)
CONVITES(id_convite PK, id_empresa FK, email, token_hash UK, papel_empresa CK, criado_por FK, expira_em, usado_em, criado_em)
MODELOS_ANALISE(id_modelo PK, id_empresa FK, id_usuario FK (autor), nome, termo_pesquisa, filtros JSONB, criado_em)
EXECUCOES(id_execucao PK, id_modelo FK, status CK, iniciado_em, concluido_em, comentarios_apagados_em)
VIDEOS(id_video PK, id_execucao FK, youtube_video_id UK, titulo, canal, publicado_em, visualizacoes, curtidas, metadados_em)
COMENTARIOS(id_comentario PK, id_video FK, youtube_comment_id UK NULL, autor_hash NULL, texto NULL, publicado_em)   -- NULL = apagado pelo expurgo de 30 dias (ADR-015)
ANALISES_SENTIMENTO(id_analise PK, id_comentario FK+UK, id_versao_modelo FK, sentimento CK, tema, justificativa, processado_em)
VERSOES_MODELO(id_versao PK, nome_modelo, versao, metricas_avaliacao JSONB, status CK)
EXEMPLOS_TREINAMENTO(id_exemplo PK, id_comentario FK NULL, texto, rotulo_fraco, rotulo_humano, split CK)
TEMAS(id_tema PK, id_execucao FK, rotulo_tema, palavras_chave)
COMENTARIO_TEMA(id_comentario FK, id_tema FK, peso)   -- N:N com atributo
jobs(id_job PK, tipo CK, id_execucao FK, status CK, tentativas, payload JSONB, criado_em, reivindicado_em, disponivel_em, motivo_espera)   -- disponivel_em/motivo_espera: job adiado até a cota do YouTube renovar (ADR-015)
jobs_dlq(id_job PK, tipo, id_execucao, erro, falhou_em)
tokens_atualizacao(... refresh token revogável e rotacionado, substituido_em — sessão)
tentativas_login(... controle de bloqueio por tentativas — segurança)
tokens_redefinicao_senha(... link de "esqueci minha senha", 30 min, uso único — segurança)
aceites_termos(... versão dos termos aceita por usuário — LGPD, ADR-012)
cadastros_pendentes(... cadastro de empresa nova à espera do link do e-mail, 24 h — ADR-014)
uso_cota_youtube(dia PK, id_empresa PK, unidades — cota da YouTube API gasta por empresa por dia do Pacífico, ADR-015)
```

**Isolamento por EMPRESA (ADR-011 em `docs/BANCO.md`).** Modelos, execuções e resultados pertencem à empresa; toda consulta filtra por `app/services/escopo.da_empresa`, nunca por `id_usuario`. Recurso de outra empresa responde 404. `papel` é global (`admin`); `papel_empresa` (`dono` | `membro`) é o papel dentro da empresa.

**Domínio vs. infraestrutura.** As 12 primeiras são **entidades de domínio** e compõem o DER da Seção 4.2.2 do TC2. As oito últimas (`jobs`, `jobs_dlq`, `tokens_atualizacao`, `tentativas_login`, `tokens_redefinicao_senha`, `aceites_termos`, `cadastros_pendentes`, `uso_cota_youtube`) são **tabelas de infraestrutura**: existem para viabilizar fila, sessão, segurança e LGPD, não representam conceitos do negócio. Elas não entram no DER — são documentadas na Seção 4.3.2 (Banco de Dados). Ao criar tabela nova, classifique-a antes de decidir onde documentar.

**Valores de CHECK:**
- `papel`: `admin` | `usuario_pme`
- `papel_empresa`: `dono` | `membro`
- `EXECUCOES.status`: `pendente` | `processando` | `concluida` | `erro`
- `sentimento`: `positivo` | `negativo` | `neutro`
- `VERSOES_MODELO.status`: `ativo` | `arquivado`
- `split`: `treino` | `validacao` | `teste`
- `jobs.tipo`: `coleta` | `inferencia` | `topicos`

Exclusão em cascata: apagar uma EXECUCAO apaga seus VIDEOS → COMENTARIOS → ANALISES.

---

## 5. Arquitetura de execução

```
Angular → API Gateway (JWT) → FastAPI
                                 ↓ publica job (tabela jobs)
              ┌──────────────────┼──────────────────┐
     Worker Coleta        Worker Inferência    Worker Tópicos
     (YouTube API)        (BERTimbau local)    (TF-IDF + NMF)
              └──────────────────┼──────────────────┘
                            PostgreSQL
```

**Formato do modelo em produção:** ponto flutuante de 32 bits (PyTorch ou ONNX). O ONNX int8 foi REPROVADO no ensaio — perdeu 4 pontos de F1 macro e mudou 16% das previsões, contra um limite de 1 ponto. Nova tentativa de quantização só com o modelo definitivo, e sempre com o portão de 1 ponto de F1 e a medição de divergência de previsões.

O `POST /execucoes` **responde 202 Accepted imediatamente** — nunca processa na requisição. Workers consomem a fila por polling com `SELECT ... FOR UPDATE SKIP LOCKED`.

**Uma execução é uma CADEIA de jobs, não um job.** Cada etapa, ao concluir, publica a seguinte **na mesma transação** em que se marca concluída; só a última marca a EXECUCAO como `concluida`. Enquanto houver etapa pendente, a execução fica em `processando` — coletar comentário sem classificar não é resultado nenhum para a PME. A ordem vive num lugar só (`backend/app/workers/pipeline.py`): `coleta → inferencia → topicos`. Tópicos fica por último porque é a etapa mais cara e a que a PME menos espera primeiro — assim uma falha nela deixa a execução em `erro` com os sentimentos já gravados, em vez de custar também a classificação. Mesma transação porque uma etapa que se marcasse concluída antes de publicar a próxima poderia morrer no meio: a execução ficaria `processando` para sempre, sem job na fila para ninguém buscar.

**Nome de marca não vira tema.** O nome do canal e as palavras do título de cada vídeo entram como stopwords **daquela execução** — mas só as que a medição confirmar: a palavra vira stopword quando 85% dos comentários que a contêm vêm de um único vídeo. Sem esse portão, "trailer" (que está num título e é assunto legítimo) sumiria junto com "renault". Sem a regra, o NMF separa os temas por MARCA em vez de por assunto, porque o nome da marca só aparece nos comentários de um vídeo e por isso é o token mais discriminativo do corpus — e a demonstração compara vídeo próprio com vídeo de concorrente, que é exatamente essa situação. Execução de um vídeo só não usa o critério (ali tudo está concentrado num vídeo por definição). Ver `backend/app/topicos/marcas.py`.

**Só comentário em português entra.** O classificador foi treinado e avaliado só em português; a coleta descarta, antes de gravar, o comentário em alfabeto não latino ou em outra língua com 3+ palavras e probabilidade ≥ 0,8 (`backend/app/workers/idioma.py`, py3langid restrito a pt/es/en/it/fr). Na dúvida, fica. O total descartado vai para o recorte (`descartados_por_idioma`); `COLETA_FILTRAR_IDIOMA=false` desliga.

**Uma análise é de um canal só.** As políticas dos YouTube API Services (III.E.2) proíbem combinar num mesmo resultado dados de canais de donos diferentes. A coleta confere o `channelId` de cada vídeo (`videos.list`) antes de ler comentários e manda para a DLQ a execução com vídeos de mais de um canal. A mesma regra roda antes, ao salvar o modelo (`backend/app/services/canal.py`): uma chamada de `videos.list`, cobrada da cota da empresa, e o formulário mostra embaixo do campo qual vídeo é de qual canal. Essa conferência é ajuda, não garantia: sem cota ou com a API fora, o modelo salva e a coleta continua barrando. O `channelId` não é gravado. A comparação próprio × concorrente (Seção 11) só volta depois da permissão de métricas derivadas, e desenhada sem juntar canais num resultado.

**Refazer os tópicos de uma execução antiga** (depois de uma melhoria no método) é `python -m app.workers.recalcular_topicos --id-execucao N --confirmar`: apaga os temas daquela execução e remodela os MESMOS comentários, sem recoletar e sem gastar cota. É comando e não rota de propósito — trocar os temas debaixo de um painel já lido é manutenção deliberada.

**O classificador é uma interface** (`backend/app/inferencia/base.py`), e o worker de inferência é transporte: ele aplica `preparar_texto`, pede um rótulo e grava. A primeira implementação é o **léxico** (SentiLex, o piso do Capítulo 5), porque um piso que classifica é melhor que um painel vazio; o BERTimbau entra como segunda implementação, sem o worker mudar. Toda análise aponta para a linha de `VERSOES_MODELO` da versão que a produziu — é o que dá sentido ao histórico depois da troca.

**Pipeline de treino (offline, fora da aplicação):** comentários → rotulagem fraca via Gemini → validação humana estratificada → fine-tuning BERTimbau no Colab → publica versão → worker de inferência carrega.

---

## 6. Regras críticas — violar quebra o projeto

1. **Nunca commitar segredos.** `.env` está no `.gitignore`. Se precisar de exemplo, crie `.env.example` com valores vazios.
2. **Anonimizar autor de comentário.** Nunca persista nome/ID do autor — só `autor_hash` (SHA-256). Exigência de LGPD, documentada e defendida na banca.
   **E nada que vem do YouTube fica mais de 30 dias** (políticas dos YouTube API Services, III.E.4.d): o expurgo (`backend/app/workers/expurgo.py`, ADR-015) apaga o texto dos comentários no 29º dia e atualiza ou apaga título e canal dos vídeos. Código novo que leia `comentarios.texto` precisa aceitar NULO; recurso novo que guarde dado da API precisa entrar no expurgo.
3. **A Gemini NÃO roda em produção.** Ela só aparece em `ml/rotulagem/`, offline. O backend em produção não tem chave de LLM.
   **Exceção prevista como TRABALHO FUTURO, não implementar:** a análise da campanha sob demanda (Seção 11, fase 4).
4. **Nunca chame `search.list` da YouTube API** — desde 1º/06/2026 ele tem cota própria de **100 chamadas por dia para o projeto inteiro** (antes custava 100 unidades da cota geral, contra 1 de `commentThreads.list`): dividido entre todas as empresas, não sustenta nem uma busca por análise. Os vídeos são curados manualmente; use os IDs direto. A cota diária (10.000 unidades, uma chave para todas as empresas) é contada e repartida por empresa; sem cota a coleta ESPERA a renovação, não falha (ADR-015, `services/cota.py`).
5. **Ordem dos rótulos vem do `model_card.json`**, nunca hardcoded. O `ml/` exporta `{id2label, max_length, versao, versao_preprocessamento}` junto dos pesos; o backend lê de lá. Hardcodar causa bug silencioso (prevê "negativo", grava "neutro"). Se a `versao_preprocessamento` do card divergir da instalada, o worker de inferência deve recusar o modelo.
6. **Conjunto de teste é só humano.** Nunca avalie o modelo contra rótulos gerados pela Gemini — a comparação vira circular e inválida. `exemplos_treinamento.split` nasce NULO e só é atribuído depois da rotulagem fraca: a amostra humana é sorteada estratificada pelo rótulo fraco (que os avaliadores não veem) e vira `teste`; o restante vai 85/15 para treino e validação.
7. **Tabela de infraestrutura não pode crescer sem limite.** `tentativas_login` e similares precisam de limpeza (apagar registros antigos na própria escrita). O free tier do Supabase tem cota de armazenamento.
8. **`class_weight='balanced'` no treino.** O corpus da Sprint 1 (2.534 comentários, rótulo fraco) é 42,6% positivo / 30,1% neutro / 27,2% negativo — mais negativo que a suposição inicial do planejamento, efeito da curadoria com campanhas de recepção crítica. A métrica que importa é **F1 macro**, não acurácia.
9. **Toda tabela nova liga RLS na própria migração que a cria:** `ALTER TABLE public."<tabela>" ENABLE ROW LEVEL SECURITY`, **sem política e sem FORCE**. Sem RLS, a API automática do Supabase (PostgREST) expõe a tabela a quem tiver a chave `anon`, que é pública. O backend não é afetado porque o papel da `DATABASE_URL` é dono das tabelas e tem BYPASSRLS; FORCE quebraria isso. `backend/tests/test_rls.py` (só contra Postgres, com `EMI_TESTE_POSTGRES_URL`) falha se alguma tabela do `public` estiver sem RLS. Ver ADR-010 em `docs/BANCO.md`.

---

## 7. Convenções

- **Nomes de tabelas/colunas em português**, batendo com o documento acadêmico (a banca compara).
- **Código, variáveis e funções em inglês**; comentários e docstrings em português.
- Python: type hints sempre, `ruff` para lint, `async` no FastAPI.
- Rotas versionadas: `/api/v1/...`
- Toda linha de log inclui o `id_execucao` quando houver — sem isso é impossível depurar execuções concorrentes.
- Migrations versionadas (Alembic), nunca alterar schema direto no painel do Supabase.
- **Git — antes de criar qualquer branch:** `git fetch origin`, `git checkout main`, `git pull`. Nunca confie no `main` local sem atualizar; ele fica velho rápido e a branch nasce sem o que já foi mergeado.
- **Todo PR tem base na `main`.** Se parecer que o PR precisa de outra base, pare e pergunte antes de abrir. Já aconteceu três vezes: o `main` local desatualizado parecia não ter o que o PR precisava (o PR #8 foi aberto contra `sprint1/lexico-e-avaliacao` porque `ml/treino/` parecia não existir na `main`, quando já estava lá desde o PR #7).

---

## 8. Estado atual (dezembro/2026)

**Desenvolvimento concluído.** A cadeia `coleta → inferencia → topicos` roda em produção (Vercel, Azure App Service B1 e Supabase), com o BERTimbau `bertimbau-emi 1.0.0` como classificador, multiempresa, convites, LGPD, cota do YouTube por empresa e expurgo de 30 dias.

**Avaliação concluída (Capítulo 5 do TCC):**
- teste estratificado de 334 comentários, gabarito de três avaliadores: F1-score macro 0,731 [0,682; 0,776], kappa de Cohen 0,601, comparado a léxico, TF-IDF com regressão logística e Gemini;
- amostra na distribuição natural (303 comentários da execução 32, Netflix Brasil, fora do corpus), pedida pela banca: F1-score macro 0,637 [0,576; 0,691], kappa de Cohen 0,502; só o BERTimbau foi avaliado. Código em `ml/amostra_natural`, resultado em `ml/amostra_natural/resultado_amostra_natural.json`;
- rodada de testes de 08/12/2026 (revisão 55325ec): backend 607 (606 aprovados, 1 ignorado), frontend 143, pipeline de IA 298 (294 aprovados, 4 ignorados); 13 casos de teste de sistema aprovados em produção.

**TCC:** versão corrigida (v17) entregue à banca em dezembro/2026. Não há novo treinamento nem nova comparação de métodos prevista; esses experimentos estão nos trabalhos futuros do Capítulo 6.

As planilhas da rotulagem humana, com texto de comentários, nunca entram no repositório (`ml/amostra_natural/planilhas/` e `respostas/` estão no `.gitignore`).

## 9. Graphify

O projeto usa **Graphify** para dar contexto estrutural do código. **Antes de sair lendo arquivos ou fazendo grep, consulte `graphify-out/GRAPH_REPORT.md`** — ele mapeia módulos, dependências e pontos de entrada, e economiza contexto.

O repositório já tem backend (API, workers, migrations), frontend (Angular), `ml/` e `preprocessamento/`. O grafo é útil agora.

**Quando regenerar (`/graphify .`):**
- ao fim de cada sprint;
- depois de merge de PR que crie módulo novo ou mude a estrutura de pastas;
- se o `GRAPH_REPORT.md` citar arquivo que não existe mais.

Se o relatório estiver desatualizado em relação ao que você encontrar no código, **confie no código** e sinalize que é hora de regenerar. A pasta `graphify-out/` é regenerável e está no `.gitignore`.

## 10. O que NÃO fazer

- Não implemente autenticação via Supabase Auth (o documento especifica JWT próprio — tem valor acadêmico).
- Não otimize para escala além de 5.000 comentários por execução.
- Não adicione Redis, Celery, RabbitMQ, Docker Compose com 6 serviços. A fila é uma tabela. Complexidade extra não cabe no prazo nem no crédito do Azure.
- Não processe coleta ou inferência dentro de uma requisição HTTP.
- Não crie o `TESTE.PY` da raiz como padrão — código solto na raiz não entra no repositório final.
- Não "limpe" os `chr(0xFE0F)` de `preprocessamento/` de volta para literais: são caracteres invisíveis, e o `ruff format` reescreve o escape `"\ufe0f"` para o literal na primeira formatação.
- Não expanda gíria no pré-processamento ("q" → "que"): é normalização semântica que os avaliadores humanos não fazem. Normalização tipográfica (`…` → `...`) pode.

---

## 11. Insights e campanhas

Decisões da equipe (24/09). **Tudo nesta seção é evolução PLANEJADA e CONDICIONADA AO PRAZO.** Nada daqui tem prioridade sobre o caminho crítico: gabarito → Kappa → treino → avaliação (Cap. 5) → workers de inferência e de tópicos. Sem esses workers não existe dado para gerar insight.

### Fluxo do produto

1. O usuário cria uma **campanha** — na interface; no banco continua sendo `MODELOS_ANALISE` (a banca compara com o documento).
2. Adiciona vídeos, cada um com **papel** (`proprio` ou `concorrente`) e **rótulo livre** opcional (ex.: "versão A").
3. Executa a análise como hoje: coleta, classificação, tópicos.
4. O painel mostra a comparação por regras e comentários representativos por tema.
5. Sob demanda, o usuário pede a **análise da campanha** em texto corrido, gerada por IA.

### Fases

- **Fase 3 — papéis, comparação por regras e comentários representativos.** Prioridade alta dentro da evolução.
- **Fase 4 — análise da campanha pela IA generativa. TRABALHO FUTURO (decidido em 25/09). Não implementar.** O UC06 é atendido pelo relatório exportável com indicadores e insights por regras (página própria para impressão).

### Três camadas de insight

1. **Regras sobre os resultados.** Cada insight é um FATO ESTRUTURADO (tipo da regra, valores, amostra de cada valor, origem), e o texto é gerado a partir dele. Nunca escreva insight como string solta.
2. **Comentários representativos por tema,** escolhidos LOCALMENTE: **o comentário de maior peso no tema, descartando os curtos demais** (menos de 40 caracteres). O peso vem do `COMENTARIO_TEMA`, que é a saída do NMF normalizada por comentário. Empate resolve pelo menor `id_comentario`, então a escolha é a mesma em toda execução do método. É extrativo — mostra um comentário real —, sem serviço externo e sem risco de invenção.

   **Isto substitui a ideia original de usar a representação do BERTimbau.** Ela foi descartada por dois motivos: um segundo modelo neural residente ao lado do classificador não cabe na memória do contêiner, e o espaço do classificador foi treinado para separar SENTIMENTO — usá-lo para achar o comentário mais central de um ASSUNTO tenderia a devolver o mais positivo ou o mais negativo, não o mais típico. O peso do NMF não tem esse viés porque o TF-IDF não sabe o que é sentimento.

   O corte de comprimento existe porque o de maior peso puro costuma ser o mais curto: um comentário de três palavras, todas do tema, tem a massa concentrada nele. "preço alto" é o mais representativo pela conta e não mostra nada à PME.
3. **Síntese em texto corrido pela Gemini** (fase 4).

### Regras de método

- Amostra mínima por afirmação; abaixo dela, o insight não é emitido.
- Variação entre execuções só vira insight acima da margem de incerteza das proporções.
- Temas NÃO casam por rótulo entre execuções (a modelagem de tópicos roda por execução). Casar por sobreposição de palavras-chave. Dentro de uma mesma execução, vídeos próprios e de concorrentes compartilham os temas — a comparação entre eles é direta.
- O insight herda o erro do classificador; o texto não afirma além dos números.

### Camada da IA generativa (fase 4)

- Disparada pelo usuário, processada como job na fila existente — nunca dentro da requisição.
- Recebe SÓ fatos agregados: percentuais, nomes de temas, palavras-chave. NUNCA texto de comentário. Os comentários representativos aparecem AO LADO do texto, escolhidos localmente.
- Todo número no texto gerado precisa existir nos fatos; senão, o texto é descartado e vale o texto por regra.
- Indisponibilidade ou erro → texto por regra, sem erro visível.
- Resultado PERSISTIDO com modelo, data, versão do prompt e fatos usados: não paga de novo a cada visita e preserva o registro se o modelo for aposentado.
- Marcado na interface como gerado por IA.
- Corresponde ao UC06 "Gerar relatório estratégico", que existe no diagrama e nunca foi implementado.

### Mudanças de modelo previstas (propostas de nome)

- `VIDEOS_MONITORADOS` (id_modelo FK, youtube_video_id, papel CK, rotulo): os vídeos que a campanha acompanha, com o papel de cada um. Substitui a lista de IDs guardada hoje em `filtros.videos`; a regra de "ao menos um vídeo" do UC02 migra para cá. Não confundir com `VIDEOS`, que é o retrato de cada coleta.
- `SINTESES` (id_modelo FK, fatos JSONB, texto, gerador, versao_prompt, criado_em): as análises geradas.
- `jobs.tipo` ganha um novo valor para a síntese.
- Ao implementar: atualizar DER, casos de uso (UC02 vira "Criar campanha"; UC06 especificado) e o argumento de LGPD do TC2 ("nenhum texto de comentário sai da infraestrutura em produção").
