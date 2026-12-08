"""Worker de coleta: consome jobs tipo 'coleta' e popula VIDEOS e COMENTARIOS.

Roda FORA do FastAPI (`python -m app.workers.runner`). A regra do CLAUDE.md é que
coleta nunca acontece dentro de uma requisição HTTP — o endpoint só enfileira.

Reprodutibilidade: os parâmetros saem de `jobs.payload`, congelados no disparo.
O worker NUNCA relê MODELOS_ANALISE; se o usuário editar o modelo no meio da
coleta, a execução continua sendo a que foi pedida.

A coleta NÃO encerra a execução: ao concluir, ela publica o job da etapa seguinte na
mesma transação e a execução segue em `processando` (`workers/pipeline.py`). Coletar
comentário sem classificar não é resultado nenhum para a PME — a execução só está
pronta quando a análise está.
"""

import asyncio
import logging
import random
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.comentario import Comentario
from app.models.execucao import Execucao
from app.models.job import Job
from app.models.modelo_analise import ModeloAnalise
from app.models.video import Video
from app.services import cota
from app.workers import fila, idioma
from app.workers.youtube import (
    ClienteYouTube,
    ComentariosDesabilitados,
    CotaEsgotada,
    ErroPermanente,
    ErroTransitorio,
    LoteComentarios,
    VideoColetado,
)

logger = logging.getLogger(__name__)

TIPO_JOB = "coleta"

# Chaves que o worker sabe interpretar. O schema do UC02 usa extra="allow", então
# o filtro pode chegar com qualquer coisa — o combinado é avisar, não quebrar.
CHAVES_CONHECIDAS = frozenset({"videos", "canais", "publicado_apos", "limite_comentarios"})

# "Comentários a partir de" é uma DATA escolhida por uma PME brasileira: começa à
# meia-noite de Brasília, não à de Greenwich. Deslocamento fixo porque o Brasil não
# tem horário de verão desde 2019, e porque `zoneinfo` no Windows depende de um
# pacote a mais (tzdata) só para isto.
FUSO_BRASILIA = timezone(timedelta(hours=-3))

# Onde o worker registra, no próprio job, o recorte que de fato aplicou. O resto do
# payload é o pedido congelado no disparo e não muda; esta chave é o resultado.
CHAVE_RECORTE = "recorte_aplicado"


@dataclass(frozen=True)
class Recorte:
    """Os filtros da coleta já interpretados — o que o worker vai de fato aplicar."""

    termo: str
    publicado_apos: date | None
    limite_informado: int | None
    limite_aplicado: int

    @property
    def inicio(self) -> datetime | None:
        if self.publicado_apos is None:
            return None
        return datetime.combine(self.publicado_apos, time.min, tzinfo=FUSO_BRASILIA)


# Espera entre tentativas: 2, 4, 8, 16s. O jitter evita que vários workers que
# tomaram 429 ao mesmo tempo voltem juntos e tomem 429 de novo.
BACKOFF_BASE = 2
JITTER_MAXIMO = 1.0


class FalhaColeta(Exception):
    """Falha que encerra o job: vai para a DLQ e marca a execução como 'erro'."""


async def _esperar(segundos: float) -> None:
    """Isolado para o teste pular a espera sem mexer no `asyncio` global."""
    await asyncio.sleep(segundos)


def _backoff(tentativa: int) -> float:
    return BACKOFF_BASE**tentativa + random.uniform(0, JITTER_MAXIMO)


def _ids_de_video(payload: dict, id_execucao: int) -> list[str]:
    """Extrai os IDs curados do filtro congelado, avisando o que não foi entendido."""
    filtros = payload.get("filtros") or {}

    desconhecidas = set(filtros) - CHAVES_CONHECIDAS
    if desconhecidas:
        # Combinado no UC02: chave que o worker não entende não derruba a coleta,
        # mas não pode passar silenciosa.
        logger.warning(
            "filtro com chave(s) desconhecida(s), ignorada(s) id_execucao=%s chaves=%s",
            id_execucao,
            sorted(desconhecidas),
        )

    if filtros.get("canais"):
        # Expandir canal em vídeos exigiria search.list (100 chamadas/dia no projeto,
        # proibido pelo CLAUDE.md). channels.list + playlistItems.list fariam isso por
        # 1 unidade, mas isso é escopo de outro card.
        logger.warning(
            "filtro 'canais' ainda não é expandido pelo worker id_execucao=%s", id_execucao
        )

    ids = [str(v).strip() for v in filtros.get("videos", []) if str(v).strip()]
    if not ids:
        raise FalhaColeta(
            "Nenhum ID de vídeo no filtro do modelo: a coleta não tem o que buscar. "
            "Informe 'videos' nos filtros (os vídeos são curados manualmente)."
        )
    return ids


def normalizar(texto: str) -> str:
    """Minúsculas e sem acento: "Tênis" e "tenis" são o mesmo termo para a PME."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def contem_termo(termo: str):
    """O filtro do termo de pesquisa: o comentário CONTÉM o termo, como a tela promete.

    Local, sobre o texto original, e não o `searchTerms` da API: o critério de busca
    do YouTube não é documentado, e o que a tela afirma tem de ser verificável.
    """
    alvo = normalizar(termo)
    return lambda texto: alvo in normalizar(texto)


def _recorte(payload: dict, id_execucao: int) -> Recorte:
    """Interpreta termo, data e limite do payload congelado.

    O cadastro já recusa valor inválido (`schemas/modelo_analise.py`). Aqui o que
    chega torto é modelo salvo antes da validação: o filtro é ignorado com aviso, no
    mesmo combinado das chaves desconhecidas — não derruba a coleta.
    """
    filtros = payload.get("filtros") or {}
    teto = settings.worker_max_comentarios_por_execucao

    publicado_apos: date | None = None
    bruto = filtros.get("publicado_apos")
    if bruto:
        try:
            publicado_apos = date.fromisoformat(str(bruto))
        except ValueError:
            logger.warning(
                "publicado_apos invalido, ignorado id_execucao=%s valor=%r", id_execucao, bruto
            )

    limite_informado: int | None = None
    bruto = filtros.get("limite_comentarios")
    if bruto is not None:
        if isinstance(bruto, int) and not isinstance(bruto, bool) and bruto >= 1:
            limite_informado = bruto
        else:
            logger.warning(
                "limite_comentarios invalido, ignorado id_execucao=%s valor=%r",
                id_execucao,
                bruto,
            )

    return Recorte(
        termo=str(payload.get("termo_pesquisa") or "").strip(),
        publicado_apos=publicado_apos,
        limite_informado=limite_informado,
        # O menor entre o pedido e o teto do worker (escopo do projeto: 5.000).
        limite_aplicado=min(limite_informado, teto) if limite_informado else teto,
    )


async def _com_retry(db: AsyncSession, job: Job, operacao, descricao: str):
    """Repete `operacao` em erro transitório, com backoff exponencial + jitter.

    O orçamento de tentativas é do JOB, não de cada chamada: um job que só toma
    429 não fica repetindo para sempre a cada vídeo da lista.
    """
    while True:
        try:
            return await operacao()
        except ErroTransitorio as erro:
            tentativas = await fila.registrar_tentativa(db, job)
            if tentativas > settings.worker_max_retries:
                raise FalhaColeta(
                    f"{descricao}: esgotadas as {settings.worker_max_retries} tentativas ({erro})"
                ) from erro

            espera = _backoff(tentativas)
            logger.warning(
                "erro transitorio, nova tentativa id_execucao=%s tentativa=%s espera=%.1fs %s: %s",
                job.id_execucao,
                tentativas,
                espera,
                descricao,
                erro,
            )
            await _esperar(espera)
        except ErroPermanente as erro:
            # Chave inválida, cota estourada, vídeo inexistente: repetir só gasta tempo.
            raise FalhaColeta(f"{descricao}: {erro}") from erro


async def _registrar_video(db: AsyncSession, job: Job, coletado: VideoColetado) -> Video:
    """Grava o vídeo na execução, antes de qualquer comentário.

    Todos os vídeos da análise são registrados, na ordem em que a API os devolveu,
    mesmo os que ficarem sem comentário: o vídeo faz parte do resultado da campanha,
    e um vídeo que sumisse do painel esconderia da empresa que ele foi pedido.
    """
    video = Video(
        id_execucao=job.id_execucao,
        youtube_video_id=coletado.youtube_video_id,
        titulo=coletado.titulo,
        canal=coletado.canal,
        publicado_em=coletado.publicado_em,
        visualizacoes=coletado.visualizacoes,
        curtidas=coletado.curtidas,
    )
    db.add(video)
    # flush para o banco atribuir o id_video que os comentários referenciam.
    await db.flush()
    return video


async def _coletar_comentarios(
    db: AsyncSession,
    job: Job,
    cliente: ClienteYouTube,
    coletado: VideoColetado,
    video: Video,
    recorte: Recorte,
    limite: int,
    max_lidos: int,
) -> LoteComentarios:
    """Coleta e persiste os comentários de um vídeo já registrado."""
    if limite <= 0 or max_lidos <= 0:
        # Parcela zerada (limite menor que o número de vídeos): nem chama a API.
        logger.warning(
            "limite esgotado, video registrado sem comentarios id_execucao=%s video=%s",
            job.id_execucao,
            coletado.youtube_video_id,
        )
        return LoteComentarios()

    try:
        lote = await _com_retry(
            db,
            job,
            lambda: cliente.listar_comentarios(
                coletado.youtube_video_id,
                limite,
                publicado_apos=recorte.inicio,
                aceitar_texto=contem_termo(recorte.termo) if recorte.termo else None,
                aceitar_idioma=idioma.aceitar if settings.coleta_filtrar_idioma else None,
                max_lidos=max_lidos,
            ),
            f"comentarios do video {coletado.youtube_video_id}",
        )
    except ComentariosDesabilitados:
        # O vídeo fica registrado com zero comentários: faz parte do resultado da
        # campanha e não pode derrubar a execução inteira.
        logger.warning(
            "video com comentarios desabilitados, registrado com zero id_execucao=%s video=%s",
            job.id_execucao,
            coletado.youtube_video_id,
        )
        return LoteComentarios()

    for comentario in lote.comentarios:
        db.add(
            Comentario(
                id_video=video.id_video,
                youtube_comment_id=comentario.youtube_comment_id,
                # Já chega hasheado do cliente — o autor original nunca entra aqui.
                autor_hash=comentario.autor_hash,
                texto=comentario.texto,
                publicado_em=comentario.publicado_em,
            )
        )

    return lote


def _parcela(total: int, partes: int) -> int:
    """Divisão por igual, arredondada para cima: 5.000 em 3 vídeos dá 1.667."""
    return -(-total // partes) if total > 0 else 0


def _ordem_de_coleta(coletado: VideoColetado) -> tuple[bool, int]:
    """Quem tem menos comentários vai primeiro; contador escondido vai por último."""
    return (coletado.comentarios_total is None, coletado.comentarios_total or 0)


async def _apagar_coleta_da_execucao(db: AsyncSession, id_execucao: int) -> int:
    """Apaga os vídeos (e seus comentários) já gravados para a execução. NÃO faz commit.

    **Por que existe.** A coleta grava tudo num commit só no fim, mas
    `fila.registrar_tentativa` commita a sessão a cada erro transitório, para a
    contagem sobreviver a uma queda do worker. Esse commit leva junto o que a coleta
    já tinha posto na sessão: os vídeos anteriores e seus comentários. Sem limpar,
    a tentativa seguinte (job devolvido pela recuperação) esbarrava no UNIQUE
    `uq_videos_execucao_video` e a execução terminava em erro em vez de retomar, e
    uma falha definitiva deixava a coleta parcial gravada numa execução em erro.

    Seguro porque, durante a coleta, a execução ainda não tem análise nem tema: as
    etapas seguintes só são publicadas quando a coleta conclui.
    """
    videos = select(Video.id_video).where(Video.id_execucao == id_execucao)
    # Comentários explicitamente, sem depender do ON DELETE CASCADE.
    await db.execute(delete(Comentario).where(Comentario.id_video.in_(videos)))
    apagados = await db.execute(delete(Video).where(Video.id_execucao == id_execucao))
    return apagados.rowcount or 0


async def processar(db: AsyncSession, job: Job, cliente: ClienteYouTube) -> int:
    """Executa um job de coleta já reivindicado. Devolve o total de comentários."""
    payload = job.payload or {}

    # Reprocessamento: começa do zero, na mesma transação da coleta nova.
    restos = await _apagar_coleta_da_execucao(db, job.id_execucao)
    if restos:
        logger.warning(
            "coleta anterior incompleta descartada, recomecando id_execucao=%s videos=%s",
            job.id_execucao,
            restos,
        )

    ids = _ids_de_video(payload, job.id_execucao)
    recorte = _recorte(payload, job.id_execucao)

    logger.info(
        "coleta iniciada id_execucao=%s videos=%s termo=%r publicado_apos=%s "
        "limite_informado=%s limite_aplicado=%s",
        job.id_execucao,
        len(ids),
        recorte.termo,
        recorte.publicado_apos,
        recorte.limite_informado,
        recorte.limite_aplicado,
    )

    videos = await _com_retry(db, job, lambda: cliente.listar_videos(ids), "metadados dos videos")

    ausentes = set(ids) - {v.youtube_video_id for v in videos}
    if ausentes:
        # Vídeo removido ou privado depois da curadoria: some da resposta da API.
        logger.warning(
            "video(s) do filtro nao retornado(s) pela API id_execucao=%s videos=%s",
            job.id_execucao,
            sorted(ausentes),
        )

    # Políticas dos YouTube API Services, III.E.2: dados de canais de donos diferentes
    # não podem ser combinados num mesmo resultado. Uma análise é de um canal só, e a
    # conferência vem antes de qualquer página de comentários, para não gastar cota.
    # A mensagem não leva o nome dos canais: ela fica na DLQ, e nome de canal é dado da
    # API, que não pode passar de 30 dias.
    canais = {v.id_canal for v in videos if v.id_canal}
    if len(canais) > 1:
        raise FalhaColeta(
            f"Os vídeos são de {len(canais)} canais diferentes. Pelas políticas da API do "
            "YouTube (III.E.2), uma análise só junta vídeos de um mesmo canal: crie um "
            "modelo de análise para cada canal."
        )

    # O limite e o teto de leitura são da EXECUÇÃO e se dividem por igual entre os
    # vídeos: com dois vídeos e limite de 5.000, cada um tem até 2.500. A coleta vai do
    # vídeo com menos comentários para o com mais, e a parcela de cada um é o que resta
    # dividido pelos vídeos que faltam; assim, a sobra de um vídeo pequeno passa para os
    # seguintes. Sem a divisão, o primeiro vídeo grande enchia o limite sozinho e os
    # outros ficavam de fora da análise.
    restante = recorte.limite_aplicado
    leitura_restante = settings.worker_max_comentarios_lidos_por_execucao
    total = lidos = por_data = por_termo = por_idioma = sem_texto = 0

    registros = [await _registrar_video(db, job, coletado) for coletado in videos]
    ordem = sorted(range(len(videos)), key=lambda i: _ordem_de_coleta(videos[i]))

    for posicao, i in enumerate(ordem):
        faltam = len(ordem) - posicao
        lote = await _coletar_comentarios(
            db,
            job,
            cliente,
            videos[i],
            registros[i],
            recorte,
            _parcela(restante, faltam),
            _parcela(leitura_restante, faltam),
        )
        gravados = len(lote.comentarios)
        restante -= gravados
        leitura_restante -= lote.lidos
        total += gravados
        lidos += lote.lidos
        por_data += lote.descartados_por_data
        por_termo += lote.descartados_por_termo
        por_idioma += lote.descartados_por_idioma
        sem_texto += lote.descartados_sem_texto

    # O recorte que de fato valeu, ao lado do pedido congelado: é o que a tela de
    # resultados mostra para deixar claro de onde saem os números. Reatribuição (e não
    # mutação) para o SQLAlchemy perceber a mudança na coluna JSON.
    job.payload = {
        **payload,
        CHAVE_RECORTE: {
            "coletado_em": datetime.now(UTC).isoformat(),
            "termo_pesquisa": recorte.termo or None,
            "publicado_apos": recorte.publicado_apos and recorte.publicado_apos.isoformat(),
            "limite_informado": recorte.limite_informado,
            "limite_aplicado": recorte.limite_aplicado,
            "comentarios_lidos": lidos,
            "comentarios_coletados": total,
            "descartados_por_data": por_data,
            "descartados_por_termo": por_termo,
            # Nulo quando o filtro está desligado: "0 descartados" afirmaria um filtro
            # que não rodou.
            "descartados_por_idioma": por_idioma if settings.coleta_filtrar_idioma else None,
            # Sempre ligado: comentário vazio nunca entra (não há o que classificar).
            "descartados_sem_texto": sem_texto,
        },
    }

    # Um commit só no fim: execução sem vídeo nenhum ou com tudo gravado, nunca
    # um meio-termo que o usuário veria como 'concluida' pela metade.
    await db.commit()

    logger.info(
        "coleta finalizada id_execucao=%s videos=%s comentarios=%s lidos=%s "
        "descartados_por_data=%s descartados_por_termo=%s descartados_por_idioma=%s "
        "descartados_sem_texto=%s",
        job.id_execucao,
        len(videos),
        total,
        lidos,
        por_data,
        por_termo,
        por_idioma,
        sem_texto,
    )
    return total


async def _descartar_parcial(db: AsyncSession, job: Job) -> None:
    """Desfaz o que a coleta tinha gravado e recarrega o job.

    O rollback desfaz o que ainda não foi commitado; o que um `registrar_tentativa`
    já commitou é apagado em seguida, e sai no mesmo commit que manda o job para a
    DLQ. Assim a execução em erro não fica com metade dos vídeos.

    O rollback expira os objetos da sessão; sem o refresh, ler `job.tipo` para
    montar a linha da DLQ dispararia um carregamento preguiçoso fora do contexto
    assíncrono do SQLAlchemy.
    """
    id_execucao = job.id_execucao  # lido antes: o rollback expira o objeto
    await db.rollback()
    await _apagar_coleta_da_execucao(db, id_execucao)
    await db.refresh(job)


def _estimativa_de_custo(payload: dict) -> int:
    """Unidades de cota que a coleta pede, lidas do payload sem registrar aviso.

    Os avisos de filtro torto saem uma vez só, em `processar`; aqui o valor inválido
    simplesmente cai no teto do worker.
    """
    filtros = payload.get("filtros") or {}
    videos = [v for v in filtros.get("videos", []) if str(v).strip()]
    teto = settings.worker_max_comentarios_por_execucao
    pedido = filtros.get("limite_comentarios")
    valido = isinstance(pedido, int) and not isinstance(pedido, bool) and pedido >= 1
    return cota.estimar_custo(len(videos), min(pedido, teto) if valido else teto)


async def _empresa_da_execucao(db: AsyncSession, id_execucao: int) -> int:
    return await db.scalar(
        select(ModeloAnalise.id_empresa)
        .join(Execucao, Execucao.id_modelo == ModeloAnalise.id_modelo)
        .where(Execucao.id_execucao == id_execucao)
    )


async def _registrar_uso(db: AsyncSession, id_empresa: int, unidades: int) -> None:
    """Soma o gasto ao dia da empresa. Nunca derruba o job: o pior caso é contar a menos."""
    try:
        await cota.registrar_uso(db, id_empresa, unidades)
    except Exception:
        await db.rollback()
        logger.exception("nao foi possivel registrar o uso de cota id_empresa=%s", id_empresa)


async def _adiar_por_cota(db: AsyncSession, job: Job, motivo: str, *, da_api: bool = False) -> None:
    """Em vez de falhar, a coleta espera a cota renovar (ADR-015)."""
    agora = datetime.now(UTC)
    if da_api:
        await cota.marcar_esgotada(db, agora)
    await fila.adiar(db, job, cota.proxima_renovacao(agora), cota.MOTIVO_COTA)
    logger.warning(
        "coleta adiada ate a renovacao da cota id_execucao=%s motivo=%s", job.id_execucao, motivo
    )


async def executar_proximo(db: AsyncSession, cliente: ClienteYouTube) -> bool:
    """Reivindica e processa um job. `False` quando não havia nada na fila.

    **Cota (ADR-015).** Antes de falar com a API, pede o orçamento da empresa. Se não
    cobre o custo estimado, o job é ADIADO até a renovação e nada é gasto. Durante a
    coleta o cliente conta as unidades e para quando o orçamento acaba. Em qualquer
    desfecho o gasto é registrado, também o da coleta que falhou: a API cobra do mesmo
    jeito.
    """
    job = await fila.reivindicar(db, TIPO_JOB)
    if job is None:
        return False

    id_empresa = await _empresa_da_execucao(db, job.id_execucao)
    orcamento = await cota.orcamento_da_empresa(db, id_empresa, datetime.now(UTC))
    custo = _estimativa_de_custo(job.payload or {})
    if orcamento < custo:
        await _adiar_por_cota(db, job, f"orcamento {orcamento} menor que o custo estimado {custo}")
        return True

    try:
        with cliente.medir(orcamento) as medida:
            await processar(db, job, cliente)
    except CotaEsgotada as erro:
        await _descartar_parcial(db, job)
        await _adiar_por_cota(db, job, str(erro), da_api=erro.da_api)
        await _registrar_uso(db, id_empresa, medida.unidades)
        return True
    except FalhaColeta as erro:
        await _descartar_parcial(db, job)
        await fila.enviar_para_dlq(db, job, str(erro))
        await _registrar_uso(db, id_empresa, medida.unidades)
        return True
    except Exception as erro:
        # Rede de segurança: nenhum job pode ficar preso em 'processando'.
        await _descartar_parcial(db, job)
        logger.exception("falha inesperada na coleta id_execucao=%s", job.id_execucao)
        await fila.enviar_para_dlq(db, job, f"erro inesperado: {erro!r}")
        await _registrar_uso(db, id_empresa, medida.unidades)
        return True

    await fila.concluir(db, job)
    await _registrar_uso(db, id_empresa, medida.unidades)
    return True
