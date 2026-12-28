from __future__ import annotations

import asyncio
import re
import unicodedata
from pathlib import Path

from app.Models.domain import Step, StepType, TestCase
from app.Services.llm import LLMClient


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return " ".join(text.split())


_STATUS_VALUES = (
    "implementado",
    "em validacao",
    "em consolidacao",
    "por homologar",
    "por concluir",
    "em desenvolvimento",
    "concluido",
    "pendente",
    "bloqueado",
    "cancelado",
)


def _status_of(line: str) -> str | None:
    low = normalize(line)
    for value in _STATUS_VALUES:
        if low == value or low.startswith(value):
            return value
    return None


_STATUS_SECTION_HEADERS = (
    "estado dos modulos",
    "status dos modulos",
    "estado das funcionalidades",
    "module status",
    "resumo dos modulos",
)

_STOPWORDS = {
    "a", "o", "as", "os", "e", "em", "de", "da", "do", "das", "dos", "na", "no",
    "nas", "nos", "para", "por", "com", "sem", "um", "uma", "ao", "aos",
    "gestao", "lista", "listagem", "modulo", "modulos", "sistema", "pagina",
    "the", "and", "of", "for", "with", "in", "to", "list", "management", "module",
}


def _stem_pt(token: str) -> str:
    if len(token) > 4 and token.endswith("s"):
        return token[:-1]
    return token


def _significant_tokens(value: str) -> set[str]:
    tokens = set(normalize(value).split())
    filtered = {_stem_pt(t) for t in tokens if len(t) > 1 and t not in _STOPWORDS}
    return filtered or {_stem_pt(t) for t in tokens}


def module_statuses(text: str) -> list[tuple[str, str]]:
    lines = [line.strip() for line in text.splitlines()]
    start: int | None = None
    end = len(lines)
    for index, line in enumerate(lines):
        low = normalize(line)
        if start is None and any(marker in low for marker in _STATUS_SECTION_HEADERS):
            start = index
        elif start is not None and (
            low.startswith("5 ")
            or "actividades tecnicas" in low
            or "atividades tecnicas" in low
            or (index > start + 2 and re.match(r"^\d+\.\s+\S", line))
        ):
            end = index
            break
    if start is None:
        return []
    modules: list[tuple[str, str]] = []
    pending = ""
    for line in lines[start + 1 : end]:
        if not line:
            continue
        low = normalize(line)
        if low in ("modulo", "estado indicativo", "estado", "status", "funcionalidade"):
            continue
        status = _status_of(line)
        if status is not None:
            if pending:
                modules.append((pending, status))
                pending = ""
            continue
        if len(line) <= 80:
            pending = line
    return modules


def match_module(label: str, modules: list[tuple[str, str]]) -> str | None:
    tokens = _significant_tokens(label)
    if not tokens:
        return None
    best: str | None = None
    best_score = 0
    for name, _status in modules:
        mod_tokens = _significant_tokens(name)
        score = len(tokens & mod_tokens)
        if score > best_score:
            best, best_score = name, score
    return best if best_score > 0 else None


def extract_text(pdf_path: str | Path) -> str:
    try:
        import pymupdf as fitz  # type: ignore[import-not-found]
    except Exception:
        import fitz  # type: ignore[import-not-found]

    document = fitz.open(str(pdf_path))
    try:
        return "\n".join(page.get_text() for page in document)
    finally:
        document.close()


_HEADING = re.compile(r"^\s*(?:#{1,6}\s+|\d+(?:\.\d+)*[\.\)]?\s+)(?P<title>\S.*)$")


def _split_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_body: list[str] = []
    for line in text.splitlines():
        match = _HEADING.match(line)
        if match and len(match.group("title")) <= 120:
            if current_title is not None:
                sections.append((current_title, current_body))
            current_title = match.group("title").strip()
            current_body = []
        elif current_title is not None:
            current_body.append(line)
    if current_title is not None:
        sections.append((current_title, current_body))
    return [
        (title, "\n".join(body).strip())
        for title, body in sections
        if any(line.strip() for line in body)
    ]


def heuristic_cases(text: str) -> list[TestCase]:
    sections = _split_sections(text)
    cases: list[TestCase] = []
    for index, (title, body) in enumerate(sections, start=1):
        cases.append(
            TestCase(
                id=f"TC-{index:03d}",
                title=title[:160],
                doc_ref=f"secao {index}",
                expected=body[:2000],
                steps=[Step(type=StepType.GOTO, target="", expect="")],
                priority="medium",
            )
        )
    if not cases:
        cases.append(
            TestCase(
                id="TC-001",
                title="Documento completo",
                doc_ref="documento",
                expected=text[:2000],
                steps=[Step(type=StepType.GOTO, target="", expect="")],
            )
        )
    return cases


async def build_cases(
    pdf_path: str | Path,
    llm: LLMClient,
    activities_text: str = "",
    routes: list[dict[str, str]] | None = None,
) -> list[TestCase]:
    text = await asyncio.to_thread(extract_text, pdf_path)
    if llm.available():
        cases = await llm.extract_test_cases(text, activities_text=activities_text, routes=routes)
        if cases:
            return cases
    return heuristic_cases(text)


_CREATE_WORDS = ("registar", "registrar", "cadastrar", "criar", "novo", "nova", "inserir", "adicionar")
_UPDATE_WORDS = ("actualizar", "atualizar", "editar", "alterar", "modificar", "actualizacao", "atualizacao")

# Ordem de dependências: configuração académica -> recursos -> cadastro -> contratos -> finanças -> administração
_ROUTE_ORDER = (
    "/academico/classes",
    "/academico/anos-lectivos",
    "/academico/politicas",
    "/configuracoes/contratos",
    "/configuracoes/multa",
    "/financeiro/metodos",
    "/motoristas/lista",
    "/monitores/lista",
    "/veiculos/lista",
    "/rotas/lista",
    "/responsaveis/lista",
    "/dependentes/lista",
    "/contratos/lista",
    "/faturas",
    "/financeiro/dividas",
    "/financeiro/relatorios",
    "/operacoes/relatorios",
    "/dashboard",
    "/administracao/perfis",
    "/administracao/utilizadores",
)


def _route_priority(path: str) -> int:
    path = (path or "").rstrip("/")
    if path in _ROUTE_ORDER:
        return _ROUTE_ORDER.index(path)
    return len(_ROUTE_ORDER)


def _operation_of(case: TestCase) -> str:
    title = normalize(case.title)
    if any(word in title for word in _UPDATE_WORDS):
        return "update"
    if any(word in title for word in _CREATE_WORDS):
        return "create"
    return "other"


def augment_cases_with_routes(
    cases: list[TestCase], routes: list[dict[str, str]]
) -> list[TestCase]:
    """Garante cobertura funcional de todos os módulos descobertos, incluindo criação e actualização.

    Para cada rota de menu sem caso correspondente, cria um caso de execução real
    (com criação + actualização nos módulos de entidades; consulta/geração em dashboards
    e relatórios). Não duplica casos já extraídos dos PDFs.
    """
    merged = [case.model_copy(deep=True) for case in cases]
    seen_ids = {c.id for c in merged}
    known_paths = {(r.get("path") or "").rstrip("/") for r in routes if r.get("path")}
    next_num = 1

    for route in routes:
        path = (route.get("path") or "").rstrip("/")
        label = (route.get("label") or path).strip()
        if not path or path in ("/login", "/logout"):
            continue
        if any((c.route_hint or "").rstrip("/") == path for c in merged):
            continue
        is_report = "relatorio" in normalize(path) or "relatorios" in normalize(label)
        is_dashboard = "dashboard" in normalize(path)
        if is_dashboard or is_report:
            title = f"Consultar e validar {label}"
            expected = (
                f"Os dados e indicadores de {label} são apresentados e correspondem às "
                "chamadas de API e aos registos do sistema."
            )
            acceptance = ["Conteúdo carregado sem erros", "Indicadores/totais confirmados na UI ou API"]
            mutates = False
        else:
            title = f"Registar e actualizar — {label}"
            expected = (
                f"É possível criar um novo registo em {label}, confirmar a sua persistência, "
                "editar/actualizar um campo e confirmar que a alteração foi guardada."
            )
            acceptance = [
                "Novo registo gravado e visível na listagem ou confirmado via API",
                "Operação de edição/actualização disponível e persistida após guardar",
            ]
            mutates = True
        while f"CRUD-{next_num:03d}" in seen_ids:
            next_num += 1
        cid = f"CRUD-{next_num:03d}"
        seen_ids.add(cid)
        merged.append(
            TestCase(
                id=cid,
                title=title,
                doc_ref="Cobertura funcional dos módulos entregues",
                route_hint=path,
                mutates_data=mutates,
                expected=expected,
                acceptance=acceptance,
                priority="high" if mutates else "medium",
            )
        )

    # Garante que cada módulo de entidade tem explicitamente um caso de actualização
    # (mesmo quando o LLM só extraiu casos de criação/consulta).
    for route in routes:
        path = (route.get("path") or "").rstrip("/")
        label = (route.get("label") or path).strip()
        if not path or path not in known_paths:
            continue
        norm_path = normalize(path)
        if any(k in norm_path for k in ("dashboard", "relatorio", "relatorios")):
            continue
        path_cases = [c for c in merged if (c.route_hint or "").rstrip("/") == path]
        if any(_operation_of(c) == "update" for c in path_cases):
            continue
        if any("actualizar" in normalize(c.title) and "registar" in normalize(c.title) for c in path_cases):
            continue
        while f"UPD-{next_num:03d}" in seen_ids:
            next_num += 1
        cid = f"UPD-{next_num:03d}"
        seen_ids.add(cid)
        merged.append(
            TestCase(
                id=cid,
                title=f"Actualizar registo existente — {label}",
                doc_ref="Cobertura de operações de actualização",
                route_hint=path,
                mutates_data=True,
                expected=(
                    f"Um registo existente em {label} pode ser editado; após guardar, o novo "
                    "valor fica persistido e visível na listagem ou confirmado via API."
                ),
                acceptance=["Formulário de edição abre com dados actuais", "Alteração guardada e confirmada"],
                priority="high",
            )
        )

    merged.sort(
        key=lambda c: (
            _route_priority((c.route_hint or "").rstrip("/")),
            0 if _operation_of(c) == "create" else (1 if _operation_of(c) == "other" else 2),
            c.id,
        )
    )
    return merged
