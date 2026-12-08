"""Testes do cliente da YouTube Data API.

Nenhum teste toca a rede: tudo passa por `httpx.MockTransport`. Gastar cota real
num teste é inaceitável — a cota diária é compartilhada pelo projeto inteiro.
"""

from datetime import UTC, datetime

import httpx
import pytest

from app.core.security import hash_token
from app.workers.youtube import (
    API_BASE,
    CABECALHO_CHAVE,
    ClienteYouTube,
    ComentariosDesabilitados,
    ErroPermanente,
    ErroTransitorio,
)

CHAVE = "chave-de-teste"
VIDEO_ID = "abc123"
ID_CANAL_AUTOR = "UC_autor_original"
NOME_AUTOR = "Fulano da Silva"


def cliente_com(handler) -> tuple[ClienteYouTube, list[httpx.Request]]:
    """Cliente apontado para um transporte falso, com o registro das requisições."""
    chamadas: list[httpx.Request] = []

    def _registrar(request: httpx.Request) -> httpx.Response:
        chamadas.append(request)
        return handler(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(_registrar))
    return ClienteYouTube(CHAVE, http), chamadas


def resposta_comentarios(*, itens: list[dict], proxima_pagina: str | None = None) -> dict:
    corpo: dict = {"items": itens}
    if proxima_pagina:
        corpo["nextPageToken"] = proxima_pagina
    return corpo


def item_comentario(
    id_comentario: str,
    *,
    com_canal: bool = True,
    texto: str | None = None,
    publicado: str = "2026-03-01T12:00:00Z",
) -> dict:
    snippet = {
        "textDisplay": texto if texto is not None else f"texto de {id_comentario}",
        "publishedAt": publicado,
        "authorDisplayName": NOME_AUTOR,
    }
    if com_canal:
        snippet["authorChannelId"] = {"value": ID_CANAL_AUTOR}
    return {"snippet": {"topLevelComment": {"id": id_comentario, "snippet": snippet}}}


# --------------------------------------------------------------------------- cota


async def test_search_list_e_recusado_pelo_cliente():
    """CLAUDE.md regra 4: search.list tem cota própria de 100 chamadas/dia no projeto."""
    cliente, chamadas = cliente_com(lambda _: httpx.Response(200, json={}))

    with pytest.raises(ErroPermanente, match=r"search\.list"):
        await cliente._get("search", {"q": "tênis"})

    assert chamadas == []


async def test_coleta_completa_usa_so_endpoints_de_1_unidade():
    def handler(request: httpx.Request) -> httpx.Response:
        if "videos" in request.url.path:
            return httpx.Response(200, json={"items": [{"id": VIDEO_ID, "snippet": {}}]})
        return httpx.Response(200, json=resposta_comentarios(itens=[item_comentario("c1")]))

    cliente, chamadas = cliente_com(handler)

    await cliente.listar_videos([VIDEO_ID])
    await cliente.listar_comentarios(VIDEO_ID, limite=100)

    caminhos = [c.url.path.removeprefix("/youtube/v3/") for c in chamadas]
    assert caminhos == ["videos", "commentThreads"]
    assert not any("search" in caminho for caminho in caminhos)


# --------------------------------------------------------------------------- vídeos


async def test_listar_videos_converte_metadados():
    item = {
        "id": VIDEO_ID,
        "snippet": {
            "title": "Campanha de verão",
            "channelTitle": "Loja Exemplo",
            "channelId": "UC-loja-exemplo",
            "publishedAt": "2026-02-10T08:30:00Z",
        },
        "statistics": {"viewCount": "15230", "likeCount": "412", "commentCount": "389"},
    }
    cliente, _ = cliente_com(lambda _: httpx.Response(200, json={"items": [item]}))

    videos = await cliente.listar_videos([VIDEO_ID])

    assert len(videos) == 1
    assert videos[0].titulo == "Campanha de verão"
    assert videos[0].canal == "Loja Exemplo"
    assert videos[0].id_canal == "UC-loja-exemplo"
    assert videos[0].visualizacoes == 15230
    assert videos[0].curtidas == 412
    assert videos[0].comentarios_total == 389
    assert videos[0].publicado_em.year == 2026


async def test_contadores_ocultos_viram_zero():
    """Quem esconde as curtidas faz a API omitir o campo — não pode quebrar a coleta."""
    item = {"id": VIDEO_ID, "snippet": {"title": "t", "channelTitle": "c"}, "statistics": {}}
    cliente, _ = cliente_com(lambda _: httpx.Response(200, json={"items": [item]}))

    videos = await cliente.listar_videos([VIDEO_ID])

    assert videos[0].visualizacoes == 0
    assert videos[0].curtidas == 0
    # Escondido não é zero: a coleta põe esse vídeo por último na divisão do limite.
    assert videos[0].comentarios_total is None


async def test_listar_videos_quebra_em_lotes_de_50():
    cliente, chamadas = cliente_com(lambda _: httpx.Response(200, json={"items": []}))

    await cliente.listar_videos([f"video{n}" for n in range(120)])

    assert len(chamadas) == 3
    assert len(chamadas[0].url.params["id"].split(",")) == 50
    assert len(chamadas[2].url.params["id"].split(",")) == 20


# --------------------------------------------------------------------------- comentários


async def test_autor_nunca_sai_do_cliente_em_texto_plano():
    """LGPD (CLAUDE.md regra 2): só o hash atravessa a fronteira do cliente."""
    cliente, _ = cliente_com(
        lambda _: httpx.Response(200, json=resposta_comentarios(itens=[item_comentario("c1")]))
    )

    comentarios = (await cliente.listar_comentarios(VIDEO_ID, limite=10)).comentarios

    assert comentarios[0].autor_hash == hash_token(ID_CANAL_AUTOR)
    conteudo = repr(comentarios[0])
    assert ID_CANAL_AUTOR not in conteudo
    assert NOME_AUTOR not in conteudo


async def test_autor_sem_canal_usa_o_nome_exibido_tambem_hasheado():
    cliente, _ = cliente_com(
        lambda _: httpx.Response(
            200, json=resposta_comentarios(itens=[item_comentario("c1", com_canal=False)])
        )
    )

    comentarios = (await cliente.listar_comentarios(VIDEO_ID, limite=10)).comentarios

    assert comentarios[0].autor_hash == hash_token(NOME_AUTOR)


async def test_pagina_ate_acabar_o_nextpagetoken():
    paginas = [
        resposta_comentarios(itens=[item_comentario("c1")], proxima_pagina="p2"),
        resposta_comentarios(itens=[item_comentario("c2")]),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        indice = 1 if request.url.params.get("pageToken") == "p2" else 0
        return httpx.Response(200, json=paginas[indice])

    cliente, chamadas = cliente_com(handler)

    comentarios = (await cliente.listar_comentarios(VIDEO_ID, limite=100)).comentarios

    assert [c.youtube_comment_id for c in comentarios] == ["c1", "c2"]
    assert len(chamadas) == 2


async def test_para_de_paginar_ao_atingir_o_limite():
    def handler(_: httpx.Request) -> httpx.Response:
        itens = [item_comentario(f"c{n}") for n in range(100)]
        return httpx.Response(200, json=resposta_comentarios(itens=itens, proxima_pagina="p"))

    cliente, chamadas = cliente_com(handler)

    comentarios = (await cliente.listar_comentarios(VIDEO_ID, limite=100)).comentarios

    assert len(comentarios) == 100
    assert len(chamadas) == 1


# --------------------------------------------------------------------------- erros


@pytest.mark.parametrize("codigo", [429, 500, 502, 503])
async def test_erros_transitorios(codigo):
    cliente, _ = cliente_com(lambda _: httpx.Response(codigo, json={}))

    with pytest.raises(ErroTransitorio):
        await cliente.listar_videos([VIDEO_ID])


async def test_timeout_e_transitorio():
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("demorou")

    cliente, _ = cliente_com(handler)

    with pytest.raises(ErroTransitorio):
        await cliente.listar_videos([VIDEO_ID])


@pytest.mark.parametrize("codigo", [400, 403, 404])
async def test_erros_permanentes(codigo):
    cliente, _ = cliente_com(lambda _: httpx.Response(codigo, json={}))

    with pytest.raises(ErroPermanente):
        await cliente.listar_videos([VIDEO_ID])


async def test_comentarios_desabilitados_tem_excecao_propria():
    """403 com reason=commentsDisabled não é falha: o vídeo simplesmente não tem."""
    corpo = {"error": {"errors": [{"reason": "commentsDisabled"}]}}
    cliente, _ = cliente_com(lambda _: httpx.Response(403, json=corpo))

    with pytest.raises(ComentariosDesabilitados):
        await cliente.listar_comentarios(VIDEO_ID, limite=10)


async def test_a_chave_vai_no_cabecalho_de_toda_chamada():
    cliente, chamadas = cliente_com(lambda _: httpx.Response(200, json={"items": []}))

    await cliente.listar_videos([VIDEO_ID])

    assert chamadas[0].headers[CABECALHO_CHAVE] == CHAVE
    assert str(chamadas[0].url).startswith(API_BASE)


async def test_a_chave_nunca_aparece_na_url():
    """A chave na query string vaza em log do httpx, de proxy e em traceback.

    Cobre os dois endpoints e a paginação: basta UMA chamada montada à mão com
    `key=` para a chave voltar a circular em texto claro nos logs.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "videos" in request.url.path:
            return httpx.Response(200, json={"items": [{"id": VIDEO_ID, "snippet": {}}]})
        pagina = request.url.params.get("pageToken")
        return httpx.Response(
            200,
            json=resposta_comentarios(
                itens=[item_comentario("c1")],
                proxima_pagina=None if pagina else "p2",
            ),
        )

    cliente, chamadas = cliente_com(handler)

    await cliente.listar_videos([VIDEO_ID])
    await cliente.listar_comentarios(VIDEO_ID, limite=200)

    assert len(chamadas) == 3, "esperado 1 videos.list + 2 páginas de commentThreads"
    for chamada in chamadas:
        url = str(chamada.url)
        assert "key=" not in url, f"chave vazou na URL: {url}"
        assert CHAVE not in url, f"chave vazou na URL: {url}"
        assert "key" not in chamada.url.params


# --------------------------------------------------------------------------- filtros


def paginas_infinitas(gerar_itens):
    """Handler que sempre tem próxima página; `gerar_itens(n_da_pagina)` monta os itens."""
    contador = {"pagina": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        contador["pagina"] += 1
        itens = gerar_itens(contador["pagina"])
        return httpx.Response(200, json=resposta_comentarios(itens=itens, proxima_pagina="p"))

    return handler


async def test_pede_a_ordem_do_mais_recente_explicitamente():
    """A interrupção pela data depende da ordem; o padrão da API não fica implícito."""
    cliente, chamadas = cliente_com(
        lambda _: httpx.Response(200, json=resposta_comentarios(itens=[item_comentario("c1")]))
    )

    await cliente.listar_comentarios(VIDEO_ID, limite=10)

    assert chamadas[0].url.params["order"] == "time"


async def test_data_minima_descarta_os_anteriores_e_para_de_paginar():
    """O primeiro comentário anterior à data encerra: as páginas seguintes só têm mais antigos."""
    itens = [
        item_comentario("novo1", publicado="2026-09-20T10:00:00Z"),
        item_comentario("novo2", publicado="2026-09-10T10:00:00Z"),
        item_comentario("velho1", publicado="2026-08-31T23:00:00Z"),
        item_comentario("velho2", publicado="2026-08-01T10:00:00Z"),
    ]
    cliente, chamadas = cliente_com(
        lambda _: httpx.Response(200, json=resposta_comentarios(itens=itens, proxima_pagina="p2"))
    )

    lote = await cliente.listar_comentarios(
        VIDEO_ID, limite=100, publicado_apos=datetime(2026, 9, 1, tzinfo=UTC)
    )

    assert [c.youtube_comment_id for c in lote.comentarios] == ["novo1", "novo2"]
    assert lote.descartados_por_data == 2
    assert lote.parou_na_data is True
    assert len(chamadas) == 1, "a página 2 só teria comentários anteriores à data"


async def test_data_minima_segue_paginando_enquanto_os_comentarios_sao_posteriores():
    def gerar(pagina: int) -> list[dict]:
        data = "2026-09-20T10:00:00Z" if pagina == 1 else "2026-08-01T10:00:00Z"
        return [item_comentario(f"p{pagina}c{n}", publicado=data) for n in range(100)]

    cliente, chamadas = cliente_com(paginas_infinitas(gerar))

    lote = await cliente.listar_comentarios(
        VIDEO_ID, limite=5000, publicado_apos=datetime(2026, 9, 1, tzinfo=UTC)
    )

    assert len(lote.comentarios) == 100
    assert len(chamadas) == 2


async def test_filtro_de_texto_descarta_e_o_limite_conta_so_os_aceitos():
    """Com filtro, o limite é de comentários ACEITOS: continua paginando até completá-lo."""

    def gerar(pagina: int) -> list[dict]:
        return [
            item_comentario(f"p{pagina}c{n}", texto="gostei do tênis" if n % 2 else "outra coisa")
            for n in range(100)
        ]

    cliente, chamadas = cliente_com(paginas_infinitas(gerar))

    lote = await cliente.listar_comentarios(
        VIDEO_ID, limite=120, aceitar_texto=lambda texto: "tênis" in texto
    )

    assert len(lote.comentarios) == 120
    assert all("tênis" in c.texto for c in lote.comentarios)
    assert len(chamadas) == 3  # 50 aceitos por página
    assert lote.lidos == 240
    assert lote.descartados_por_termo == 120
    # Com filtro, a página vai cheia: custa a mesma unidade e rende mais candidatos.
    assert all(c.url.params["maxResults"] == "100" for c in chamadas)


async def test_filtro_de_idioma_descarta_conta_e_vem_depois_do_termo():
    itens = [
        item_comentario("pt", texto="que propaganda linda, chorei"),
        item_comentario("es", texto="me gustó mucho el comercial"),
        item_comentario("en", texto="this ad is amazing"),
        item_comentario("termo", texto="this is not about shoes at all"),
    ]
    cliente, chamadas = cliente_com(
        lambda _: httpx.Response(200, json=resposta_comentarios(itens=itens))
    )

    lote = await cliente.listar_comentarios(
        VIDEO_ID,
        limite=10,
        aceitar_texto=lambda texto: "shoes" not in texto,
        aceitar_idioma=lambda texto: texto.startswith("que"),
    )

    assert [c.youtube_comment_id for c in lote.comentarios] == ["pt"]
    assert lote.descartados_por_idioma == 2
    assert lote.descartados_por_termo == 1, "quem cai nos dois conta como termo"
    assert chamadas[0].url.params["maxResults"] == "100", "com filtro, a página vai cheia"


async def test_comentario_sem_texto_e_descartado_e_contado_antes_dos_filtros():
    """A API devolve às vezes comentário vazio; sem texto, ele iria ao classificador como neutro."""
    itens = [
        item_comentario("ok", texto="que propaganda linda"),
        item_comentario("vazio", texto=""),
        item_comentario("espacos", texto="  \n "),
    ]
    cliente, _ = cliente_com(lambda _: httpx.Response(200, json=resposta_comentarios(itens=itens)))

    lote = await cliente.listar_comentarios(
        VIDEO_ID,
        limite=10,
        aceitar_texto=lambda texto: "propaganda" in texto,
        aceitar_idioma=lambda texto: texto.startswith("que"),
    )

    assert [c.youtube_comment_id for c in lote.comentarios] == ["ok"]
    assert lote.lidos == 3
    assert lote.descartados_sem_texto == 2
    assert lote.descartados_por_termo == 0, "vazio não é 'sem o termo'"
    assert lote.descartados_por_idioma == 0, "vazio não é 'outro idioma'"


async def test_comentario_sem_texto_e_descartado_mesmo_sem_filtro():
    itens = [item_comentario("vazio", texto=""), item_comentario("ok", texto="gostei")]
    cliente, _ = cliente_com(lambda _: httpx.Response(200, json=resposta_comentarios(itens=itens)))

    lote = await cliente.listar_comentarios(VIDEO_ID, limite=10)

    assert [c.youtube_comment_id for c in lote.comentarios] == ["ok"]
    assert lote.descartados_sem_texto == 1


async def test_teto_de_leitura_protege_a_cota_quando_o_filtro_descarta_tudo():
    cliente, chamadas = cliente_com(
        paginas_infinitas(lambda p: [item_comentario(f"p{p}c{n}") for n in range(100)])
    )

    lote = await cliente.listar_comentarios(
        VIDEO_ID, limite=5000, aceitar_texto=lambda _texto: False, max_lidos=250
    )

    assert lote.comentarios == []
    assert lote.lidos == 250
    assert len(chamadas) == 3
    assert chamadas[-1].url.params["maxResults"] == "50"
