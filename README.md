# Emi YouTube Analytics

Plataforma desenvolvida como Trabalho de Conclusão de Curso de Ciência da Computação (UNIP, 2026). Ela coleta comentários de vídeos publicitários do YouTube, classifica o sentimento de cada um (positivo, negativo ou neutro) com um BERTimbau ajustado e executado localmente, agrupa os comentários em temas (TF-IDF e NMF) e apresenta os resultados em painel e relatório para pequenas e médias empresas.

É um protótipo acadêmico. Os resultados de avaliação abaixo valem para as condições descritas no TCC e não são conclusivos quanto à generalização para outros contextos publicitários.

Autores: Giovana Fonseca Batscher, Giovanne da Silva Bordotti, João Antônio Marques Santana de Souza e Luan Donato Medeiros Moreno. Orientação: Prof.ª M.ª Stephany Oliveira.

## Estrutura

| Pasta | Conteúdo |
|---|---|
| `backend/` | API REST (FastAPI), autenticação JWT, workers de coleta, inferência, tópicos e expurgo; migrações Alembic |
| `frontend/` | Interface em Angular |
| `ml/` | Pipeline de IA: amostragem, rotulagem fraca, concordância, treino, avaliação e amostra natural |
| `preprocessamento/` | Pacote compartilhado de pré-processamento, idêntico no treino e na inferência |
| `lexico/` | Pacote compartilhado do classificador léxico (SentiLex) |
| `docs/` | Banco de dados (`BANCO.md`) e implantação (`DEPLOY.md`) |

## Como executar

- Backend e workers: ver `backend/README.md`.
- Frontend: em `frontend/`, `npm ci` e `npm start`.
- Implantação (Vercel, Azure App Service e Supabase): ver `docs/DEPLOY.md`.
- Testes: `pytest` em `backend/` e em `ml/tests`; `npm test` em `frontend/`.

As variáveis de ambiente estão descritas em `env.example`. Nenhum segredo é versionado.

## Resultados do classificador

| Avaliação | Comentários | F1-score macro (IC 95%) | Kappa de Cohen com o gabarito | Arquivo |
|---|---|---|---|---|
| Teste estratificado, gabarito de três avaliadores | 334 | 0,731 (0,682 a 0,776) | 0,601 | `ml/avaliacao/saida/resultado_avaliacao.json` |
| Amostra na distribuição natural (vídeos fora do corpus) | 303 | 0,637 (0,576 a 0,691) | 0,502 | `ml/amostra_natural/resultado_amostra_natural.json` |

No teste estratificado, o BERTimbau foi comparado ao classificador léxico (0,553), a um classificador TF-IDF com regressão logística (0,699) e à Gemini (0,829). A amostra natural avaliou só o BERTimbau. A concordância entre os avaliadores (kappa de Fleiss) foi de 0,658 no teste estratificado e de 0,536 na amostra natural (`ml/concordancia/resultado_kappa.json` e o arquivo da amostra natural).

## Dados e privacidade

- O texto dos comentários não é versionado: corpus, planilhas dos avaliadores e pesos do modelo ficam fora do repositório (`.gitignore`).
- O autor de cada comentário é guardado só como hash SHA-256.
- Na plataforma, o texto dos comentários coletados é apagado em até 30 dias, conforme as políticas dos YouTube API Services; os resultados agregados permanecem.

## Reprodutibilidade

Código, métricas agregadas e instrumentos de pesquisa estão depositados no Zenodo: https://doi.org/10.5281/zenodo.24085854 (versão 1.0.0, revisão 379751d).
