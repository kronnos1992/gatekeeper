from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.Models.config import project_root
from app.Models.domain import (
    Decision,
    Evidence,
    Report,
    RunState,
    RunStatus,
    TestCase,
    TestResult,
    Verdict,
)
from app.Services.pipeline.report import build_report

ROOT = project_root()
RUNS = ROOT / "runs"
UI = RUNS / "_inspect" / "ui"
UI3 = RUNS / "_inspect" / "ui3"
RUN_ID = "cgma-20261209"
RUN_DIR = RUNS / RUN_ID
EVID = RUN_DIR / "evidence"

REQ = "RAD CGMAPRO (04-12-26)"
ACT = "Relatorio Tecnico 09-12-2026"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


CASES = [
    dict(id="TC-00", title="Conformidade de ambito (RAD vs entrega)", v=Verdict.PARTIAL, c=0.8,
         p="high", shots=[(UI, "dashboard.png")],
         r="Back-office de transporte escolar entregue; o Portal publico do RAD "
           "(Inicio, Quem Somos, Servicos, Frota, Parceiros, Orcamento, Contactos) nao existe. "
           "Modulos RAD mapeiam parcialmente: Clientes->Alunos/Encarregados, Viagens->Rotas, "
           "Financeiro->Mensalidades/Cobrancas, Utilizadores/Permissoes->Administracao; "
           "Documentos/Operacoes apenas parcial."),
    dict(id="TC-01", title="Autenticacao com credenciais validas", v=Verdict.PASS, c=0.95,
         p="high", shots=[(UI, "00_login.png"), (UI, "01_after_login.png")],
         r="Login UI em /login (campos username/password, botao 'Entrar no Sistema') redireciona "
           "para /dashboard. API POST /api/v1/auth/login devolve 200 com JWT. SUPER_ADMIN."),
    dict(id="TC-02", title="Rejeicao de credenciais invalidas", v=Verdict.PASS, c=0.95,
         p="high", shots=[],
         r="POST /api/v1/auth/login com senha errada devolve 401 (success=false)."),
    dict(id="TC-03", title="Controlo de acesso a endpoints (JWT)", v=Verdict.PASS, c=0.95,
         p="high", shots=[],
         r="GET /api/v1/guardians/table sem token devolve 401 AUTHENTICATION_REQUIRED; com token 200. "
           "124 permissoes no catalogo; endpoints protegidos."),
    dict(id="TC-04", title="Gestao de alunos/dependentes", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "dependentes_lista.png")],
         r="Pagina /dependentes/lista renderiza tabela; GET /api/v1/students/table 200."),
    dict(id="TC-05", title="Gestao de encarregados", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI, "responsaveis_lista.png")],
         r="Pagina /responsaveis/lista renderiza; GET /api/v1/guardians/table 200."),
    dict(id="TC-06", title="Anos lectivos", v=Verdict.PASS, c=0.85,
         p="medium", shots=[(UI, "academico_anos-lectivos.png")],
         r="Pagina renderiza apos espera longa (~16s); GET /api/v1/academic-years/table 200. "
           "Funcional, mas com latencia elevada."),
    dict(id="TC-07", title="Classes escolares", v=Verdict.FAIL, c=0.85,
         p="high", shots=[(UI, "academico_classes.png")],
         r="/academico/classes fica em branco (sem conteudo) e nao dispara nenhuma chamada de API "
           "de dados, mesmo apos ~34s. Menu expoe a funcionalidade, mas a pagina esta quebrada."),
    dict(id="TC-08", title="Matriculas", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI, "academico_matriculas.png")],
         r="Pagina renderiza; GET /api/v1/student-enrollments/table 200."),
    dict(id="TC-09", title="Politicas financeiras academicas", v=Verdict.PARTIAL, c=0.7,
         p="medium", shots=[(UI3, "academico_politicas.png")],
         r="/academico/politicas fica em branco (apenas /auth/me). A API /academic-billing-policies/table "
           "existe (200) mas e consumida pela pagina errada (/contratos/ciclo-vida): mapeamento partido."),
    dict(id="TC-10", title="Lista de contratos", v=Verdict.FAIL, c=0.85,
         p="high", shots=[(UI, "contratos_lista.png")],
         r="/contratos/lista fica em branco e nao chama contracts/table (so /auth/me), apesar de "
           "/api/v1/contracts/table responder 200. Pagina quebrada."),
    dict(id="TC-11", title="Ciclo de vida contratual", v=Verdict.PARTIAL, c=0.7,
         p="high", shots=[(UI3, "contratos_ciclo-vida.png")],
         r="Pagina renderiza mas carrega /academic-billing-policies/table (recurso errado em vez de "
           "contratos); estado 'A processar...' e lista vazia. Funcionalidade nao confiavel."),
    dict(id="TC-12", title="Regras contratuais / configuracao", v=Verdict.PASS, c=0.9,
         p="medium", shots=[(UI3, "configuracoes_contratos.png")],
         r="/configuracoes/contratos renderiza regras versionadas; GET /configurations/contract 200."),
    dict(id="TC-13", title="Mensalidades / faturas", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "faturas.png")],
         r="/faturas (Mensalidades) renderiza; GET /api/v1/billings/table 200."),
    dict(id="TC-14", title="Cobrancas", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "financeiro_cobrancas.png")],
         r="/financeiro/cobrancas renderiza; GET /api/v1/charges/table 200."),
    dict(id="TC-15", title="Obrigacoes financeiras", v=Verdict.PARTIAL, c=0.75,
         p="medium", shots=[(UI3, "financeiro_obrigacoes.png")],
         r="Pagina renderiza mas declara 'Liquidacao autonoma e recebimentos mistos ainda nao estao "
           "disponiveis por HTTP'. Funcionalidade incompleta."),
    dict(id="TC-16", title="Pagamentos", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI, "financeiro_pagamentos.png")],
         r="/financeiro/pagamentos renderiza; GET /api/v1/payments/table 200."),
    dict(id="TC-17", title="Operacoes de pagamento", v=Verdict.PARTIAL, c=0.6,
         p="medium", shots=[(UI3, "financeiro_operacoes.png")],
         r="Pagina apresenta formularios (individual, lote, recebimento unico), mas nao foi possivel "
           "confirmar execucao/transacao real. Requer dados e testes transacionais."),
    dict(id="TC-18", title="Transaccoes", v=Verdict.PASS, c=0.85,
         p="medium", shots=[(UI3, "financeiro_transaccoes.png")],
         r="/financeiro/transaccoes renderiza; GET /api/v1/payment-transactions/table 200. "
           "Latencia elevada (observado ~56s numa navegacao)."),
    dict(id="TC-19", title="Historico de cobrancas", v=Verdict.PASS, c=0.9,
         p="medium", shots=[(UI3, "financeiro_historico.png")],
         r="/financeiro/historico renderiza; GET /api/v1/charge-histories/table 200."),
    dict(id="TC-20", title="Metodos de pagamento", v=Verdict.PASS, c=0.9,
         p="medium", shots=[(UI3, "financeiro_metodos.png")],
         r="/financeiro/metodos renderiza; GET /api/v1/configurations/payment-methods/table 200."),
    dict(id="TC-21", title="Multas e penalizacoes (config)", v=Verdict.PARTIAL, c=0.6,
         p="medium", shots=[(UI3, "configuracoes_multa.png")],
         r="Pagina renderiza; /configurations/penalty 200. Porem os tiers progressivos aparecem "
           "todos a 15% (Tier1 11-15, Tier2 16-30, Tier3 31+) — configuracao suspeita de erro."),
    dict(id="TC-22", title="Dividas", v=Verdict.NOT_IMPLEMENTED, c=0.9,
         p="high", shots=[(UI, "dashboard.png")],
         r="Menu lateral marca 'Dividas' como 'Em breve'. Sem rota/pagina funcional."),
    dict(id="TC-23", title="Relatorios de gestao", v=Verdict.NOT_IMPLEMENTED, c=0.9,
         p="high", shots=[(UI, "dashboard.png")],
         r="Menu lateral marca 'Relatorios' como 'Em breve'. Sem implementacao."),
    dict(id="TC-24", title="Gestao de frota (veiculos)", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI, "veiculos_lista.png")],
         r="/veiculos/lista renderiza; GET /api/v1/vehicles/table 200."),
    dict(id="TC-25", title="Rotas de transporte", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "rotas_lista.png")],
         r="/rotas/lista renderiza; GET /api/v1/routes/table 200."),
    dict(id="TC-26", title="Motoristas", v=Verdict.PASS, c=0.85,
         p="medium", shots=[(UI, "motoristas_lista.png")],
         r="/motoristas/lista renderiza (apos espera longa); GET /api/v1/drivers/table 200."),
    dict(id="TC-27", title="Monitores", v=Verdict.PASS, c=0.9,
         p="medium", shots=[(UI3, "monitores_lista.png")],
         r="/monitores/lista renderiza; GET /api/v1/monitors/table 200."),
    dict(id="TC-28", title="Gestao de utilizadores", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI, "administracao_utilizadores.png")],
         r="/administracao/utilizadores renderiza; GET /api/v1/users/table 200 (2 utilizadores)."),
    dict(id="TC-29", title="Perfis de acesso", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "administracao_perfis.png")],
         r="/administracao/perfis renderiza; GET /api/v1/roles/table 200 (1 perfil 'Gestor')."),
    dict(id="TC-30", title="Permissoes", v=Verdict.PASS, c=0.9,
         p="high", shots=[(UI3, "administracao_permissoes.png")],
         r="/administracao/permissoes renderiza; GET /api/v1/permissions/table 200 (124 permissoes)."),
    dict(id="TC-31", title="Integracao AppyPay (pagamentos)", v=Verdict.BLOCKED, c=0.8,
         p="high", shots=[],
         r="Relatorio de atividades indica AppyPay 'Por concluir'. Nao ha evidencia de referencias/"
           "notificacoes/reconciliacao. Bloqueado por credenciais de homologacao."),
    dict(id="TC-32", title="Integracao WhatsApp (notificacoes)", v=Verdict.BLOCKED, c=0.8,
         p="medium", shots=[],
         r="Relatorio de atividades indica WhatsApp 'Por concluir'. Sem evidencia de envio/confirmacao."),
    dict(id="TC-33", title="Portal publico institucional", v=Verdict.NOT_IMPLEMENTED, c=0.9,
         p="high", shots=[(UI, "dashboard.png")],
         r="Nao existem rotas publicas (Inicio, Quem Somos, Servicos, Frota, Parceiros, Contactos). "
           "A raiz serve apenas a SPA de login/back-office."),
    dict(id="TC-34", title="Pedidos de orcamento e contacto", v=Verdict.NOT_IMPLEMENTED, c=0.9,
         p="high", shots=[],
         r="Nao existe formulario de orcamento/contacto publico (RAD 3.3/4)."),
    dict(id="TC-35", title="Desempenho (<3s) — NFR", v=Verdict.FAIL, c=0.8,
         p="high", shots=[],
         r="TTFB variavel (0.28-2s), mas navegacoes completas no browser observadas entre ~4s e ~56s "
           "(varias >30s); nao cumpre o alvo consistente <3s."),
    dict(id="TC-36", title="TLS/HTTPS", v=Verdict.PASS, c=0.95,
         p="medium", shots=[],
         r="Servico servido em HTTPS (https://app.cgmapro.co.ao)."),
    dict(id="TC-37", title="Protecao de endpoints/seguranca", v=Verdict.PASS, c=0.9,
         p="high", shots=[],
         r="Endpoints devolvem 401 sem token; login rejeita senha invalida (401). JWT aceito com Bearer."),
    dict(id="TC-38", title="Responsividade / UI-UX (mobile-first)", v=Verdict.UNVERIFIABLE, c=0.4,
         p="low", shots=[(UI, "dashboard.png")],
         r="Layout de back-office observado em desktop; nao foi feita auditoria multi-dispositivo/"
           "acessibilidade (contraste, toque 44-48px, tipografia) nesta execucao."),
    dict(id="TC-39", title="Documentacao tecnica/OpenAPI entregue", v=Verdict.UNVERIFIABLE, c=0.3,
         p="medium", shots=[],
         r="Relatorio declara OpenAPI/Swagger e 258 schemas, mas /v3/api-docs nao esta exposto (404). "
           "Sem artefactos para confirmar."),
    dict(id="TC-40", title="Testes automatizados declarados", v=Verdict.UNVERIFIABLE, c=0.3,
         p="medium", shots=[],
         r="Relatorio cita 3.119 testes backend e 45/45 frontend, sem logs/relatorios originais. "
           "Nao verificavel por evidencia."),
]


def prepare() -> list[TestResult]:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    EVID.mkdir(parents=True, exist_ok=True)
    results: list[TestResult] = []
    for case in CASES:
        evidence: list[Evidence] = []
        for src_dir, name in case["shots"]:
            src = src_dir / name
            if not src.exists():
                continue
            dest_name = f"{case['id']}_{name}"
            shutil.copyfile(src, EVID / dest_name)
            evidence.append(Evidence(kind="screenshot", path=f"evidence/{dest_name}", note="sessao admin"))
        results.append(
            TestResult(
                case_id=case["id"],
                title=case["title"],
                verdict=case["v"],
                confidence=case["c"],
                severity=case["p"],
                reasoning=case["r"],
                evidence=evidence,
            )
        )
    return results


def render(report: Report) -> None:
    env = Environment(
        loader=FileSystemLoader(str(ROOT / "app" / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    html = env.get_template("report.html.j2").render(report=report, evidence_base=".")
    (RUN_DIR / "report.html").write_text(html, encoding="utf-8")


async def render_pdf() -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.goto((RUN_DIR / "report.html").as_uri())
            await page.wait_for_timeout(500)
            await page.pdf(path=str(RUN_DIR / "report.pdf"), format="A4", print_background=True)
        finally:
            await browser.close()


def main() -> None:
    results = prepare()
    report = build_report(RUN_ID, "CGMAPRO - Gestao de Transporte Escolar (app.cgmapro.co.ao)", results)
    report.recommendations = [
        "Clarificar o ambito: o RAD pede Portal publico + Dashboard; a entrega e um back-office de "
        "gestao de transporte escolar. Formalizar o que sera aceite nesta fase.",
        "Corrigir paginas em branco: /academico/classes, /academico/politicas e /contratos/lista.",
        "Corrigir mapeamento de servicos: /contratos/ciclo-vida consome academic-billing-policies; "
        "/academico/politicas esta inacessivel.",
        "Rever configuracao de multas progressivas (tiers todos a 15%).",
        "Completar obrigacoes (liquidacao autonoma/recebimentos mistos) e operacoes de pagamento.",
        "Implementar ou remover do menu os itens 'Em breve': Dividas e Relatorios.",
        "Tratar desempenho: varias navegacoes >30s; validar NFR <3s.",
        "Concluir integracoes AppyPay e WhatsApp com evidencias de homologacao.",
        "Disponibilizar OpenAPI/Swagger e relatorios de testes como evidencia de aceitacao.",
    ] + report.recommendations
    report.summary = (
        "REJECT - "f"{sum(r.verdict == Verdict.FAIL for r in results)} falhas, "
        f"{sum(r.verdict == Verdict.PARTIAL for r in results)} parciais, "
        f"{sum(r.verdict == Verdict.NOT_IMPLEMENTED for r in results)} nao implementadas, "
        f"{sum(r.verdict == Verdict.BLOCKED for r in results)} bloqueadas, "
        f"{sum(r.verdict == Verdict.UNVERIFIABLE for r in results)} nao verificaveis. "
        "Back-office parcialmente funcional; portal publico ausente, modulos quebrados, "
        "integracoes por concluir e desempenho fora do alvo."
    )

    render(report)
    asyncio.run(render_pdf())

    stamp = _now()
    cases = [
        TestCase(id=c["id"], title=c["title"], expected=c["r"], priority=c["p"], doc_ref=REQ)
        for c in CASES
    ]
    state = RunState(
        id=RUN_ID,
        status=RunStatus.DONE,
        progress=100,
        message="Concluido (validacao autenticada UI+API)",
        requirements_name="RAD_Especificacao_Funcional_e_UIUX_Portal_Plataforma_CGMAPRO.pdf",
        activities_name="DOC-20261209-WA0000.pdf (Relatorio Tecnico)",
        cases=cases,
        results=results,
        report=report,
        created_at=stamp,
        updated_at=stamp,
    )
    (RUN_DIR / "state.json").write_text(state.model_dump_json(indent=2), encoding="utf-8")

    print("RUN", RUN_ID, "->", RUN_DIR)
    print("decision:", report.decision)
    for v in Verdict:
        print(f"  {v.value:16} {sum(r.verdict == v for r in results)}")
    print("html:", RUN_DIR / "report.html")
    print("pdf :", RUN_DIR / "report.pdf")


if __name__ == "__main__":
    main()
