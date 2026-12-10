"""Apura a amostra natural: concordância, proporção real de cada classe e o BERTimbau.

Três perguntas, nesta ordem:

1. **Os avaliadores concordam?** Kappa de Fleiss, pela mesma leitura e validação da
   Sprint 1 (`ml/concordancia/calcular_concordancia.py`). Abaixo de 0,60 o relatório
   sai marcado, como manda a Seção 4.1.2.2.
2. **Quantos neutros existem de fato?** Proporção de cada classe no gabarito, com
   intervalo de Wilson de 95%. Só vale porque o sorteio foi simples (`sortear.py`).
3. **Como o modelo se sai?** O rótulo que a plataforma gravou para cada comentário
   (`analises_sentimento`) contra o gabarito: F1-score macro com intervalo por
   bootstrap, matriz de confusão, kappa de Cohen e a distribuição prevista contra a
   do gabarito, que é a pergunta do viés para o positivo.

**O gabarito é o voto da maioria.** Empate 1-1-1 vai para a pauta de desempate; sem
`--consenso`, esses comentários ficam fora das métricas do modelo, e o relatório diz
quantos foram. Com `--consenso`, vale a coluna `decisao` da pauta preenchida.

**Só números saem daqui.** `resultado_amostra_natural.json` não tem texto nem id: pode
ir para o Apêndice G e para o repositório. As planilhas e a pauta, que têm texto,
ficam em `respostas/`, fora do git.

Uso:
    python -m ml.amostra_natural.avaliar
    python -m ml.amostra_natural.avaliar --consenso <pauta_desempate.xlsx preenchida>
"""

import argparse
import asyncio
import json
import logging
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
from openpyxl import load_workbook

from ml.amostra_natural.sortear import ARQUIVO_AMOSTRA, DIRETORIO
from ml.avaliacao.metricas import avaliar_previsoes, intervalo_bootstrap
from ml.concordancia.calcular_concordancia import executar, gravar_pauta_desempate
from ml.concordancia.kappa import (
    META_KAPPA,
    ConcordanciaDegenerada,
    classificar_landis_koch,
    kappa_cohen,
)
from ml.config import CLASSES, dsn_postgres

logger = logging.getLogger("amostra_natural.avaliar")

DIRETORIO_RESPOSTAS = DIRETORIO / "respostas"
ARQUIVO_RESULTADO = DIRETORIO / "resultado_amostra_natural.json"
Z_95 = 1.959963984540054


def intervalo_wilson(sucessos: int, total: int, z: float = Z_95) -> tuple[float, float]:
    """Intervalo de Wilson para uma proporção.

    Escolhido no lugar do intervalo de Wald (p ± z·√(p(1-p)/n)) porque não sai de
    [0, 1] e continua razoável quando a proporção é pequena, que é justamente o caso
    que a banca levantou: se os neutros forem raros, o Wald seria o mais enganoso.
    """
    if total < 1:
        raise ValueError("proporcao sem observacoes")
    if not 0 <= sucessos <= total:
        raise ValueError("sucessos fora de [0, total]")
    p = sucessos / total
    denominador = 1 + z**2 / total
    centro = (p + z**2 / (2 * total)) / denominador
    margem = z * math.sqrt(p * (1 - p) / total + z**2 / (4 * total**2)) / denominador
    # Nas pontas a conta dá 0 e 1 exatos; o arredondamento de ponto flutuante não.
    baixo = 0.0 if sucessos == 0 else max(0.0, centro - margem)
    alto = 1.0 if sucessos == total else min(1.0, centro + margem)
    return baixo, alto


def distribuicao(rotulos: Sequence[str], classes: Sequence[str] = CLASSES) -> dict[str, dict]:
    """Quantidade, proporção e IC de Wilson de cada classe."""
    contagem = Counter(rotulos)
    desconhecidas = set(contagem) - set(classes)
    if desconhecidas:
        raise ValueError(f"classes fora do conjunto fechado: {sorted(desconhecidas)}")
    total = len(rotulos)
    resultado = {}
    for classe in classes:
        baixo, alto = intervalo_wilson(contagem[classe], total)
        resultado[classe] = {
            "n": contagem[classe],
            "proporcao": contagem[classe] / total,
            "ic95": [baixo, alto],
        }
    return resultado


def aplicar_consenso(
    gabarito: Mapping[int, str], empates: Sequence[int], decisoes: Mapping[int, str]
) -> tuple[dict[int, str], list[int]]:
    """Completa o gabarito com a decisão do consenso para os empates.

    Só empates entram: a pauta também lista comentários com dúvida coletiva que já
    têm maioria, e o consenso não troca um voto de maioria (o Kappa já foi calculado
    sobre ele). Devolve o gabarito e os empates que continuaram sem decisão.
    """
    completo = dict(gabarito)
    sem_decisao = []
    for id_comentario in empates:
        decisao = decisoes.get(id_comentario)
        if decisao in CLASSES:
            completo[id_comentario] = decisao
        else:
            sem_decisao.append(id_comentario)
    return completo, sem_decisao


def ler_consenso(caminho: Path) -> dict[int, str]:
    """Lê a coluna `decisao` da pauta de desempate preenchida."""
    livro = load_workbook(caminho, read_only=True, data_only=True)
    aba = livro["desempate"]
    linhas = aba.iter_rows(values_only=True)
    cabecalho = [str(c).strip() if c is not None else "" for c in next(linhas)]
    coluna_id = cabecalho.index("id_comentario")
    coluna_decisao = cabecalho.index("decisao")
    decisoes = {}
    for linha in linhas:
        if linha[coluna_id] is None:
            continue
        decisao = linha[coluna_decisao]
        if decisao is not None and str(decisao).strip():
            decisoes[int(linha[coluna_id])] = str(decisao).strip().lower()
    return decisoes


def apurar_modelo(
    gabarito: Mapping[int, str], previsoes: Mapping[int, str], classes: Sequence[str] = CLASSES
) -> dict:
    """Métricas do modelo sobre os comentários que têm gabarito e previsão."""
    ids = sorted(set(gabarito) & set(previsoes))
    if not ids:
        raise ValueError("nenhum comentario com gabarito e previsao ao mesmo tempo")
    verdadeiros = [gabarito[i] for i in ids]
    previstos = [previsoes[i] for i in ids]

    metricas = avaliar_previsoes(verdadeiros, previstos, classes)
    ic = intervalo_bootstrap(verdadeiros, previstos, classes)
    try:
        cohen: float | None = kappa_cohen(verdadeiros, previstos)
    except ConcordanciaDegenerada:
        cohen = None

    dist_gabarito = distribuicao(verdadeiros, classes)
    dist_prevista = distribuicao(previstos, classes)
    return {
        "total_avaliado": len(ids),
        "acuracia": metricas.acuracia,
        "f1_macro": metricas.f1_macro,
        "ic95_f1_macro": list(ic["macro"]),
        "precisao_macro": metricas.precisao_macro,
        "revocacao_macro": metricas.revocacao_macro,
        "kappa_cohen_com_gabarito": cohen,
        "por_classe": {
            classe: {
                "precisao": metricas.por_classe[classe].precisao,
                "revocacao": metricas.por_classe[classe].revocacao,
                "f1": metricas.por_classe[classe].f1,
                "ic95_f1": list(ic[classe]) if classe in ic else None,
                "suporte": metricas.por_classe[classe].suporte,
            }
            for classe in classes
        },
        "matriz_confusao": {
            "linhas": "gabarito",
            "colunas": "previsto",
            "valores": metricas.confusao,
        },
        "distribuicao_prevista": dist_prevista,
        "diferenca_prevista_menos_gabarito_pontos": {
            classe: round(
                100 * (dist_prevista[classe]["proporcao"] - dist_gabarito[classe]["proporcao"]), 1
            )
            for classe in classes
        },
    }


async def carregar_previsoes(
    conexao: asyncpg.Connection, ids: Sequence[int]
) -> tuple[dict[int, str], list[str]]:
    """O rótulo gravado pela plataforma e a versão do modelo que o produziu."""
    linhas = await conexao.fetch(
        """
        SELECT a.id_comentario, a.sentimento, vm.nome_modelo, vm.versao
        FROM analises_sentimento a
        JOIN versoes_modelo vm ON vm.id_versao = a.id_versao_modelo
        WHERE a.id_comentario = ANY($1::int[])
        """,
        list(ids),
    )
    previsoes = {linha["id_comentario"]: linha["sentimento"] for linha in linhas}
    versoes = sorted({f"{linha['nome_modelo']} {linha['versao']}" for linha in linhas})
    return previsoes, versoes


def relatar(resultado: dict) -> None:
    c = resultado["concordancia"]
    g = resultado["gabarito"]
    m = resultado["modelo"]
    logger.info("")
    logger.info("=== Amostra natural: execucao %s ===", resultado["id_execucao"])
    logger.info("populacao %s, amostra %s", resultado["populacao"], resultado["tamanho"])
    kappa = c["kappa_fleiss"]
    logger.info(
        "Kappa de Fleiss: %s (%s)%s",
        f"{kappa:.3f}" if kappa is not None else "indefinido",
        c["faixa_landis_koch"],
        "" if c["atingiu_meta"] else "  << ABAIXO DA META DE 0,60",
    )
    logger.info(
        "unanimes %s, maioria %s, empates %s (%s resolvidos no consenso)",
        c["unanimes"],
        c["maioria_simples"],
        c["empates"],
        c["empates_resolvidos_no_consenso"],
    )
    logger.info("")
    logger.info("Gabarito (%s comentarios):", g["total"])
    for classe, valor in g["distribuicao"].items():
        baixo, alto = valor["ic95"]
        logger.info(
            "  %-9s %4d  %5.1f%%  [%4.1f%%; %4.1f%%]",
            classe,
            valor["n"],
            100 * valor["proporcao"],
            100 * baixo,
            100 * alto,
        )
    logger.info("")
    logger.info("Modelo: %s", ", ".join(resultado["versoes_modelo"]))
    baixo, alto = m["ic95_f1_macro"]
    logger.info(
        "F1 macro %.3f [%.3f; %.3f]  acuracia %.1f%%",
        m["f1_macro"],
        baixo,
        alto,
        100 * m["acuracia"],
    )
    for classe, valor in m["por_classe"].items():
        logger.info(
            "  %-9s P %.3f  R %.3f  F1 %.3f  (suporte %s)",
            classe,
            valor["precisao"],
            valor["revocacao"],
            valor["f1"],
            valor["suporte"],
        )
    logger.info(
        "Previsto menos gabarito, em pontos: %s", m["diferenca_prevista_menos_gabarito_pontos"]
    )
    logger.info("Matriz (linhas = gabarito, colunas = previsto):")
    for classe, linha in m["matriz_confusao"]["valores"].items():
        logger.info("  %-9s %s", classe, [linha[outra] for outra in CLASSES])


async def avaliar(diretorio_respostas: Path, consenso: Path | None, normalizar: bool) -> dict:
    if not ARQUIVO_AMOSTRA.exists():
        raise SystemExit(f"{ARQUIVO_AMOSTRA} nao existe: rode antes o sortear.py")
    amostra = json.loads(ARQUIVO_AMOSTRA.read_text(encoding="utf-8"))

    resultado_kappa, por_avaliador = executar(diretorio_respostas, normalizar)

    ids_planilhas = set(resultado_kappa.gabarito) | set(resultado_kappa.empates)
    if ids_planilhas != set(amostra["ids"]):
        raise SystemExit(
            "as planilhas nao cobrem exatamente a amostra sorteada: "
            f"{len(ids_planilhas)} ids nas planilhas, {len(amostra['ids'])} na amostra"
        )

    decisoes = ler_consenso(consenso) if consenso else {}
    gabarito, sem_decisao = aplicar_consenso(
        resultado_kappa.gabarito, resultado_kappa.empates, decisoes
    )
    if resultado_kappa.desempate and not consenso:
        gravar_pauta_desempate(
            resultado_kappa, por_avaliador, diretorio_respostas / "pauta_desempate.xlsx"
        )

    conexao = await asyncpg.connect(dsn_postgres())
    try:
        previsoes, versoes = await carregar_previsoes(conexao, sorted(gabarito))
    finally:
        await conexao.close()

    rotulos_gabarito = [gabarito[i] for i in sorted(gabarito)]
    resultado = {
        "data_utc": datetime.now(UTC).isoformat(),
        "id_execucao": amostra["id_execucao"],
        "metodo_amostra": amostra["metodo"],
        "semente": amostra["semente"],
        "populacao": amostra["populacao"],
        "tamanho": amostra["tamanho"],
        "concordancia": {
            "kappa_fleiss": resultado_kappa.fleiss,
            "faixa_landis_koch": (
                classificar_landis_koch(resultado_kappa.fleiss)
                if resultado_kappa.fleiss is not None
                else None
            ),
            "meta_kappa": META_KAPPA,
            "atingiu_meta": resultado_kappa.atingiu_meta,
            "kappa_cohen_por_par": resultado_kappa.cohen_por_par,
            "kappa_fleiss_por_classe": resultado_kappa.fleiss_por_classe,
            "distribuicao_por_avaliador": resultado_kappa.distribuicao_por_avaliador,
            "unanimes": resultado_kappa.unanimes,
            "maioria_simples": resultado_kappa.maioria_simples,
            "empates": len(resultado_kappa.empates),
            "empates_resolvidos_no_consenso": len(resultado_kappa.empates) - len(sem_decisao),
            "duvidas_coletivas": len(resultado_kappa.duvidas_coletivas),
        },
        "gabarito": {
            "total": len(rotulos_gabarito),
            "fora_por_empate_sem_decisao": len(sem_decisao),
            "distribuicao": distribuicao(rotulos_gabarito),
        },
        "versoes_modelo": versoes,
        "sem_previsao": len(set(gabarito) - set(previsoes)),
        "modelo": apurar_modelo(gabarito, previsoes),
    }
    ARQUIVO_RESULTADO.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    relatar(resultado)
    logger.info("")
    logger.info("resultado -> %s (so numeros: nenhum texto, nenhum id)", ARQUIVO_RESULTADO)
    return resultado


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--respostas", type=Path, default=DIRETORIO_RESPOSTAS)
    parser.add_argument("--consenso", type=Path, default=None)
    parser.add_argument(
        "--normalizar", action="store_true", help="aceita 'Positivo', 'pos' etc. e registra"
    )
    argumentos = parser.parse_args()

    logging.basicConfig(level="INFO", format="%(message)s", stream=sys.stdout)
    asyncio.run(avaliar(argumentos.respostas, argumentos.consenso, argumentos.normalizar))


if __name__ == "__main__":
    main()
