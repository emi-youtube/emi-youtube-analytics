import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { afterEach, describe, expect, it } from 'vitest';

import { environment } from '../../../environments/environment';
import { ResultadoExecucao } from '../../core/api/resultados.models';
import { ResultadosHttpService, ResultadosService } from '../../core/api/resultados.service';
import { RESULTADOS_DEMO } from '../../core/mock/dados-demo';
import { MINIMO_COMENTARIOS_PARA_TEMAS, Resultado } from './resultado';

describe('Resultado', () => {
  let httpMock: HttpTestingController;

  afterEach(() => httpMock.verify());

  function renderizar(resultado: ResultadoExecucao): HTMLElement {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: ResultadosService, useClass: ResultadosHttpService },
        {
          provide: ActivatedRoute,
          useValue: { snapshot: { paramMap: convertToParamMap({ id: '12' }) } },
        },
      ],
    });
    httpMock = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(Resultado);
    httpMock.expectOne(`${environment.apiBaseUrl}/execucoes/12/resultado`).flush(resultado);
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
  }

  function semTemas(total: number): ResultadoExecucao {
    const base = RESULTADOS_DEMO.get(12)!;
    return { ...base, temas: [], distribuicao: { ...base.distribuicao, total } };
  }

  it('sem tema por falta de volume, diz o mínimo e quantos comentários a execução tem', () => {
    const tela = renderizar(semTemas(40));

    const nota = tela.querySelector('[data-testid="sem-temas"]')!.textContent!;
    expect(nota).toContain(`a partir de ${MINIMO_COMENTARIOS_PARA_TEMAS} comentários`);
    expect(nota).toContain('tem 40');
    expect(nota).not.toContain('ainda não roda');
  });

  it('sem tema com volume suficiente, explica que sobrou pouco texto', () => {
    const tela = renderizar(semTemas(500));

    const nota = tela.querySelector('[data-testid="sem-temas"]')!.textContent!;
    expect(nota).toContain('sobrou pouco texto');
    expect(nota).not.toContain('a partir de');
  });

  it('depois do expurgo de 30 dias, avisa e mostra o vídeo sem título pelo ID', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const [primeiro, ...resto] = base.videos;
    const tela = renderizar({
      ...base,
      comentarios_apagados_em: '2026-10-23T10:30:00Z',
      comentarios_representativos: [],
      videos: [{ ...primeiro, video: { ...primeiro.video, titulo: '', canal: '' } }, ...resto],
    });

    const conteudo = tela.textContent!.replace(/\s+/g, ' ');
    expect(conteudo).toContain('Os comentários desta análise foram apagados');
    expect(conteudo).toContain(`Título apagado · ${primeiro.video.youtube_video_id}`);
    expect(conteudo).not.toContain('Comentários representativos');
  });

  it('o recorte diz que só português entra e quantos saíram por idioma', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar({ ...base, recorte: { ...base.recorte, descartados_por_idioma: 7 } });

    const recorte = tela.querySelector('.recorte')!.textContent!.replace(/\s+/g, ' ');
    expect(recorte).toContain('só português · 7 em outros idiomas descartados');
  });

  it('o recorte mostra quantos comentários vazios a coleta descartou', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar({ ...base, recorte: { ...base.recorte, descartados_sem_texto: 28 } });

    const recorte = tela.querySelector('.recorte')!.textContent!.replace(/\s+/g, ' ');
    expect(recorte).toContain('Sem texto');
    expect(recorte).toContain('28 comentários vazios descartados');
  });

  it('sem comentário vazio descartado, o recorte não mostra a linha', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar({ ...base, recorte: { ...base.recorte, descartados_sem_texto: 0 } });

    expect(tela.querySelector('.recorte')!.textContent).not.toContain('Sem texto');
  });

  it('coleta anterior ao filtro de idioma diz que todos os idiomas entraram', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar({
      ...base,
      recorte: { ...base.recorte, descartados_por_idioma: null },
    });

    expect(tela.querySelector('.recorte')!.textContent).toContain(
      'todos (coleta anterior ao filtro)',
    );
  });

  it('separa o que o Emi calcula do que vem do YouTube (políticas da API, III.E.4.h)', () => {
    const tela = renderizar(RESULTADOS_DEMO.get(12)!);

    const aviso = tela.querySelector('[data-testid="aviso-origem-metricas"]')!.textContent!;
    expect(aviso.replace(/\s+/g, ' ')).toContain(
      'calculados pelo Emi e não são métricas do YouTube',
    );
  });

  it('mostra o selo do YouTube com link para o vídeo analisado (diretrizes de marca)', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar(base);

    const selo = tela.querySelector<HTMLAnchorElement>('[data-testid="selo-youtube"]')!;
    expect(selo.getAttribute('href')).toBe(
      `https://www.youtube.com/watch?v=${base.videos[0].video.youtube_video_id}`,
    );
    expect(selo.querySelector('img')!.getAttribute('alt')).toBe('Developed with YouTube');
  });

  it('mostra o F1 do teste com gabarito humano, e não o da validação', () => {
    const base = RESULTADOS_DEMO.get(12)!;
    const tela = renderizar({
      ...base,
      versao_modelo: {
        ...base.versao_modelo!,
        metricas_avaliacao: { f1_macro: 0.7313, acuracia: 0.7365, exemplos_teste: 334 },
      },
    });

    const linha = tela.querySelector('[data-testid="f1-gabarito-humano"]')!;
    expect(linha.querySelector('dt')!.textContent).toContain(
      'F1 macro (teste com gabarito humano)',
    );
    expect(linha.querySelector('dd')!.textContent!.trim()).toBe('0,73');
    expect(tela.textContent).toContain('334 comentários rotulados por pessoas');
    expect(tela.textContent).not.toContain('(validação)');
  });

  it('com temas, não mostra a nota', () => {
    const tela = renderizar(RESULTADOS_DEMO.get(12)!);

    expect(tela.querySelector('[data-testid="sem-temas"]')).toBeNull();
  });

  it('"Baixar relatório" está habilitado e abre a página de impressão da execução', () => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: ResultadosService, useClass: ResultadosHttpService },
        {
          provide: ActivatedRoute,
          useValue: { snapshot: { paramMap: convertToParamMap({ id: '12' }) } },
        },
      ],
    });
    httpMock = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(Resultado);

    httpMock
      .expectOne(`${environment.apiBaseUrl}/execucoes/12/resultado`)
      .flush(RESULTADOS_DEMO.get(12)!);
    fixture.detectChanges();

    const link = [...(fixture.nativeElement as HTMLElement).querySelectorAll('a')].find((a) =>
      a.textContent?.includes('Baixar relatório'),
    );
    expect(link).toBeDefined();
    expect(link!.getAttribute('href')).toBe('/resultados/12/relatorio');
    expect(link!.hasAttribute('disabled')).toBe(false);
  });
});
