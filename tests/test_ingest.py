from app.Services.pipeline.ingest import (
    _split_sections,
    augment_cases_with_routes,
    heuristic_cases,
    match_module,
    module_statuses,
)


def test_sections_split():
    text = "1. Login\nfaz login\n\n2. Faturas\nemite fatura\n"
    sections = _split_sections(text)
    assert [title for title, _ in sections] == ["Login", "Faturas"]


def test_sections_split_keeps_section_with_leading_blank_line():
    text = "1. Login\n\nfaz login com sucesso\n\n2. Relatórios\n\ngera PDF\n"
    sections = _split_sections(text)
    assert [title for title, _ in sections] == ["Login", "Relatórios"]
    assert "faz login" in sections[0][1]


def test_match_module_ignores_stopwords():
    modules = [("Gestão de Veículos", "implementado"), ("Gestão de Contratos", "em validacao")]
    assert match_module("Gestão de Contratos", modules) == "Gestão de Contratos"
    assert match_module("Gestão de Faturas", modules) is None


def test_module_statuses_parses_generic_table():
    doc = (
        "3. Resumo dos Módulos\n"
        "Módulo\nEstado\n"
        "Faturação\nEm validação\n"
        "Pagamentos\nImplementado\n"
        "4. Próxima secção\n"
        "Outro texto\n"
    )
    assert module_statuses(doc) == [
        ("Faturação", "em validacao"),
        ("Pagamentos", "implementado"),
    ]


def test_heuristic_ids_and_steps():
    cases = heuristic_cases("1. Login\nfaz login\n2. Faturas\nemite fatura\n")
    assert [case.id for case in cases] == ["TC-001", "TC-002"]
    assert cases[0].steps[0].type.value == "goto"


def test_heuristic_fallback_single_case():
    cases = heuristic_cases("texto sem cabecalhos\napenas corpo")
    assert len(cases) == 1
    assert cases[0].id == "TC-001"


def test_augment_cases_covers_every_route_and_updates():
    from app.Models.domain import TestCase

    routes = [
        {"path": "/academico/anos-lectivos", "label": "Anos lectivos"},
        {"path": "/veiculos/lista", "label": "Veículos"},
        {"path": "/dashboard", "label": "Dashboard"},
    ]
    cases = [TestCase(id="TC-001", title="Registar novo ano lectivo", route_hint="/academico/anos-lectivos")]
    result = augment_cases_with_routes(cases, routes)
    hints = {(c.route_hint, c.title) for c in result}
    assert any(p == "/academico/anos-lectivos" and "actualizar" in t.lower() for p, t in hints)
    assert any(p == "/veiculos/lista" and "registar e actualizar" in t.lower() for p, t in hints)
    assert any(p == "/dashboard" and "consultar" in t.lower() for p, t in hints)
    assert result[0].route_hint == "/academico/anos-lectivos"
