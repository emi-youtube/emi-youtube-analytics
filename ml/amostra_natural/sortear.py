"""Sorteia a amostra natural e gera as três planilhas de rotulagem.

**Por que um sorteio simples, e não estratificado.** O gabarito da Sprint 1
(`ml/amostra/sortear_amostra_humana.py`) foi estratificado pelo rótulo fraco, para que
as três classes tivessem volume parecido; por isso a proporção de classes dele NÃO
estima a proporção real. A pergunta da banca é outra: quantos neutros existem de
fato nos comentários de uma campanha? Só um sorteio simples faz a proporção da
amostra estimar a da população.

**A população é uma execução real**, de vídeos públicos fora do corpus de treino:
todos os comentários da execução que têm texto e foram classificados. Assim o mesmo
teste mede o modelo em vídeos inéditos, agora contra gabarito humano (a validação
por vídeo da Seção 5.2.4 usou rótulo fraco).

**Tamanho:** Cochran com correção para população finita, a mesma fórmula da Seção
4.1.2.1 (`tamanho_cochran`), com margem de 5% e 95% de confiança.

**Nada vai para o banco.** A amostra fica em `amostra.json`, só com ids e metadados.
As planilhas têm o texto dos comentários e ficam em `planilhas/`, fora do git: o
repositório é público, e o texto sai do banco no expurgo de 30 dias (ADR-015), então
as planilhas também precisam ser apagadas até lá.

As planilhas são as mesmas da Sprint 1 (`montar_planilha`): sem o rótulo do modelo,
ordem embaralhada diferente para cada avaliador, lista suspensa nas classes.

Uso:
    python -m ml.amostra_natural.sortear --id-execucao <N>
    python -m ml.amostra_natural.sortear --id-execucao <N> --refazer
"""

import argparse
import asyncio
import json
import logging
import random
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import asyncpg

from ml.amostra.gerar_planilhas_avaliadores import AVALIADORES, montar_planilha
from ml.amostra.sortear_amostra_humana import tamanho_cochran
from ml.config import DIRETORIO_ML, SEMENTE, dsn_postgres

logger = logging.getLogger("amostra_natural.sortear")

DIRETORIO = DIRETORIO_ML / "amostra_natural"
DIRETORIO_PLANILHAS = DIRETORIO / "planilhas"
ARQUIVO_AMOSTRA = DIRETORIO / "amostra.json"

METODO = "aleatoria simples sem reposicao"


def sortear_ids(ids: Sequence[int], tamanho: int, semente: int = SEMENTE) -> list[int]:
    """Sorteio simples sem reposição, reproduzível.

    Ordena antes de sortear: a ordem em que o banco devolve as linhas não é garantida,
    e sem a ordenação a mesma semente poderia sortear comentários diferentes.
    """
    if tamanho < 1:
        raise ValueError("a amostra precisa de ao menos um comentario")
    ordenados = sorted(set(ids))
    if tamanho >= len(ordenados):
        return ordenados
    return sorted(random.Random(semente).sample(ordenados, tamanho))


async def carregar_populacao(conexao: asyncpg.Connection, id_execucao: int) -> list[asyncpg.Record]:
    """Comentários da execução com texto e com classificação gravada.

    Sem texto (já expurgado) não há o que rotular; sem análise não há o que avaliar.
    """
    return await conexao.fetch(
        """
        SELECT c.id_comentario, c.texto
        FROM comentarios c
        JOIN videos v ON v.id_video = c.id_video
        JOIN analises_sentimento a ON a.id_comentario = c.id_comentario
        WHERE v.id_execucao = $1
          AND c.texto IS NOT NULL
          AND btrim(c.texto) <> ''
        ORDER BY c.id_comentario
        """,
        id_execucao,
    )


async def status_da_execucao(conexao: asyncpg.Connection, id_execucao: int) -> str | None:
    return await conexao.fetchval(
        "SELECT status FROM execucoes WHERE id_execucao = $1", id_execucao
    )


def gravar_planilhas(linhas: list[tuple[int, str]], diretorio: Path, semente: int) -> None:
    diretorio.mkdir(parents=True, exist_ok=True)
    for indice, avaliador in enumerate(AVALIADORES):
        # Mesma regra da Sprint 1: ordem diferente por avaliador, reproduzível.
        embaralhadas = linhas[:]
        random.Random(semente + indice).shuffle(embaralhadas)
        caminho = diretorio / f"{avaliador}.xlsx"
        montar_planilha(embaralhadas, avaliador).save(caminho)
        logger.info("  %s -> %s", avaliador, caminho)


async def sortear(id_execucao: int, refazer: bool, semente: int = SEMENTE) -> dict:
    if ARQUIVO_AMOSTRA.exists() and not refazer:
        raise SystemExit(
            f"{ARQUIVO_AMOSTRA} ja existe. Sortear de novo depois que a rotulagem "
            "comecou invalida o teste; use --refazer so se ninguem rotulou ainda."
        )

    conexao = await asyncpg.connect(dsn_postgres())
    try:
        status = await status_da_execucao(conexao, id_execucao)
        if status is None:
            raise SystemExit(f"execucao {id_execucao} nao existe")
        if status != "concluida":
            raise SystemExit(f"execucao {id_execucao} esta '{status}'; espere chegar a 'concluida'")
        populacao = await carregar_populacao(conexao, id_execucao)
    finally:
        await conexao.close()

    if not populacao:
        raise SystemExit(f"execucao {id_execucao} nao tem comentario com texto e analise")

    textos = {r["id_comentario"]: r["texto"] for r in populacao}
    tamanho = tamanho_cochran(len(textos))
    ids = sortear_ids(list(textos), tamanho, semente)

    logger.info("execucao %s: populacao de %s comentarios", id_execucao, len(textos))
    logger.info("amostra (Cochran, e = 5%%): %s comentarios", len(ids))

    gravar_planilhas([(i, textos[i]) for i in ids], DIRETORIO_PLANILHAS, semente)

    amostra = {
        "data_utc": datetime.now(UTC).isoformat(),
        "id_execucao": id_execucao,
        "metodo": METODO,
        "semente": semente,
        "populacao": len(textos),
        "tamanho": len(ids),
        "ids": ids,
    }
    ARQUIVO_AMOSTRA.write_text(json.dumps(amostra, indent=2), encoding="utf-8")
    logger.info("amostra -> %s (so ids, sem texto)", ARQUIVO_AMOSTRA)
    logger.info("")
    logger.info("NAO commite as planilhas: tem texto de terceiros e o repositorio e publico.")
    logger.info("Apague planilhas e respostas ate o expurgo de 30 dias da execucao.")
    return amostra


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id-execucao", type=int, required=True)
    parser.add_argument("--refazer", action="store_true")
    argumentos = parser.parse_args()

    logging.basicConfig(level="INFO", format="%(message)s", stream=sys.stdout)
    asyncio.run(sortear(argumentos.id_execucao, argumentos.refazer))


if __name__ == "__main__":
    main()
