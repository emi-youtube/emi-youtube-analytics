# Amostra natural

Teste com gabarito humano numa execução real, sem estratificar, pedido pela banca em
07/12/2026: medir quantos neutros existem de fato e como o BERTimbau se sai em vídeos
fora do corpus. O protocolo é o da Seção 4.1.2 do TCC, com sorteio simples no lugar do
estratificado.

## Ordem

1. Ambiente do `ml/` (`pip install -r ml/requirements-dev.txt`) e `.env` da raiz com a
   `DATABASE_URL` do banco onde a execução rodou.
2. Sorteio e planilhas, depois que a execução estiver `concluida`:

       python -m ml.amostra_natural.sortear --id-execucao <N>

   Grava `amostra.json` (só ids) e `planilhas/avaliador_1.xlsx` a `avaliador_3.xlsx`.
3. Cada avaliador recebe só a própria planilha e rotula sozinho, pelo manual do
   Apêndice A, sem conversar com os outros antes de todos terminarem.
4. As três planilhas preenchidas voltam para `respostas/`, com os mesmos nomes.
5. Apuração:

       python -m ml.amostra_natural.avaliar

   O kappa sai antes de qualquer discussão. Se houver empate 1-1-1, a pauta fica em
   `respostas/pauta_desempate.xlsx`: a reunião de consenso preenche a coluna
   `decisao` dos empates, e a apuração roda de novo com
   `--consenso respostas/pauta_desempate.xlsx`.
6. Só `resultado_amostra_natural.json` sai daqui: tem números, sem texto e sem id.

## Texto de terceiros

`planilhas/` e `respostas/` têm o texto dos comentários e estão no `.gitignore`. Elas
precisam ser apagadas até o expurgo de 30 dias da execução (ADR-015), que apaga o
mesmo texto do banco. Não envie as planilhas a nenhuma ferramenta de IA.
