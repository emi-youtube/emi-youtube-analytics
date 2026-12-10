"""Testes da amostra natural: sorteio, intervalo de Wilson, consenso e métricas.

Só as funções puras. O que toca banco e planilha é o mesmo código da Sprint 1
(`montar_planilha`, `executar`), já coberto pelos testes dela.
"""

import math

import pytest

from ml.amostra.sortear_amostra_humana import tamanho_cochran
from ml.amostra_natural.avaliar import (
    aplicar_consenso,
    apurar_modelo,
    distribuicao,
    intervalo_wilson,
)
from ml.amostra_natural.sortear import sortear_ids

# ------------------------------------------------------------------ sorteio


def test_sorteio_e_reproduzivel_com_a_mesma_semente():
    ids = list(range(1, 1001))
    assert sortear_ids(ids, 278, 42) == sortear_ids(ids, 278, 42)


def test_sorteio_muda_com_a_semente():
    ids = list(range(1, 1001))
    assert sortear_ids(ids, 278, 42) != sortear_ids(ids, 278, 43)


def test_sorteio_nao_depende_da_ordem_em_que_o_banco_devolve():
    ids = list(range(1, 1001))
    assert sortear_ids(ids, 278, 42) == sortear_ids(list(reversed(ids)), 278, 42)


def test_sorteio_tem_o_tamanho_pedido_sem_repetir_e_dentro_da_populacao():
    ids = list(range(10, 2010))
    amostra = sortear_ids(ids, 322, 42)
    assert len(amostra) == len(set(amostra)) == 322
    assert set(amostra) <= set(ids)
    assert amostra == sorted(amostra)


def test_populacao_menor_que_a_amostra_entra_inteira():
    assert sortear_ids([5, 3, 9], 10, 42) == [3, 5, 9]


def test_amostra_vazia_e_recusada():
    with pytest.raises(ValueError):
        sortear_ids([1, 2, 3], 0, 42)


@pytest.mark.parametrize(("populacao", "esperado"), [(1000, 278), (2000, 323), (3000, 341)])
def test_tamanho_segue_cochran_da_secao_4_1_2_1(populacao, esperado):
    assert tamanho_cochran(populacao) == esperado


# ------------------------------------------------------------------ Wilson


def test_wilson_de_metade_confere_com_o_valor_publicado():
    # 5 em 10: centro 0,5 e margem 1,96·√(0,025 + 0,0096)/1,384 = 0,2634
    baixo, alto = intervalo_wilson(5, 10)
    assert baixo == pytest.approx(0.2366, abs=1e-4)
    assert alto == pytest.approx(0.7634, abs=1e-4)


def test_wilson_de_zero_comeca_em_zero_e_nao_e_degenerado():
    baixo, alto = intervalo_wilson(0, 50)
    assert baixo == 0.0
    assert 0 < alto < 0.1


def test_wilson_fica_dentro_de_zero_e_um():
    for sucessos in (0, 1, 49, 50):
        baixo, alto = intervalo_wilson(sucessos, 50)
        assert 0.0 <= baixo <= sucessos / 50 <= alto <= 1.0


def test_wilson_recusa_entrada_invalida():
    with pytest.raises(ValueError):
        intervalo_wilson(1, 0)
    with pytest.raises(ValueError):
        intervalo_wilson(11, 10)


# ------------------------------------------------------------------ distribuição


def test_distribuicao_soma_um_e_conta_cada_classe():
    rotulos = ["positivo"] * 5 + ["negativo"] * 3 + ["neutro"] * 2
    dist = distribuicao(rotulos)
    assert [dist[c]["n"] for c in ("positivo", "negativo", "neutro")] == [5, 3, 2]
    assert math.isclose(sum(v["proporcao"] for v in dist.values()), 1.0)


def test_distribuicao_mostra_classe_ausente_com_zero():
    dist = distribuicao(["positivo", "negativo"])
    assert dist["neutro"]["n"] == 0
    assert dist["neutro"]["ic95"][0] == 0.0


def test_distribuicao_recusa_classe_desconhecida():
    with pytest.raises(ValueError):
        distribuicao(["positivo", "misto"])


# ------------------------------------------------------------------ consenso


def test_consenso_so_completa_empates():
    gabarito = {1: "positivo", 2: "negativo"}
    completo, sem_decisao = aplicar_consenso(
        gabarito, empates=[3, 4], decisoes={2: "neutro", 3: "neutro"}
    )
    assert completo == {1: "positivo", 2: "negativo", 3: "neutro"}
    assert sem_decisao == [4]


def test_consenso_ignora_decisao_fora_das_classes():
    completo, sem_decisao = aplicar_consenso({}, empates=[7], decisoes={7: "talvez"})
    assert completo == {}
    assert sem_decisao == [7]


# ------------------------------------------------------------------ modelo


def test_apurar_modelo_acerto_total():
    gabarito = {1: "positivo", 2: "negativo", 3: "neutro", 4: "neutro"}
    resultado = apurar_modelo(gabarito, dict(gabarito))
    assert resultado["f1_macro"] == pytest.approx(1.0)
    assert resultado["acuracia"] == pytest.approx(1.0)
    assert resultado["diferenca_prevista_menos_gabarito_pontos"] == {
        "positivo": 0.0,
        "negativo": 0.0,
        "neutro": 0.0,
    }


def test_apurar_modelo_mede_a_diferenca_de_distribuicao():
    # gabarito: 2 neutros em 4; modelo leu um neutro como positivo
    gabarito = {1: "positivo", 2: "negativo", 3: "neutro", 4: "neutro"}
    previsoes = {1: "positivo", 2: "negativo", 3: "neutro", 4: "positivo"}
    resultado = apurar_modelo(gabarito, previsoes)
    diferenca = resultado["diferenca_prevista_menos_gabarito_pontos"]
    assert diferenca == {"positivo": 25.0, "negativo": 0.0, "neutro": -25.0}
    assert resultado["matriz_confusao"]["valores"]["neutro"]["positivo"] == 1
    assert resultado["total_avaliado"] == 4


def test_apurar_modelo_usa_so_o_que_tem_gabarito_e_previsao():
    gabarito = {1: "positivo", 2: "negativo", 3: "neutro"}
    previsoes = {1: "positivo", 2: "negativo", 9: "neutro"}
    assert apurar_modelo(gabarito, previsoes)["total_avaliado"] == 2


def test_apurar_modelo_sem_intersecao_e_erro():
    with pytest.raises(ValueError):
        apurar_modelo({1: "positivo"}, {2: "positivo"})
