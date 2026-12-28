from __future__ import annotations

import asyncio
import html
import json
import os
from pathlib import Path
from uuid import uuid4

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.Models.config import project_root
from app.Models.domain import Decision, Report, TestResult, Verdict

BLOCKING_VERDICTS = (Verdict.NOT_IMPLEMENTED, Verdict.BLOCKED, Verdict.UNVERIFIABLE)
VERIFIED_VERDICTS = (Verdict.PASS, Verdict.FAIL, Verdict.PARTIAL)
_pdf_locks: dict[str, asyncio.Lock] = {}


def _atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def build_report(
    run_id: str,
    system: str,
    results: list[TestResult],
    methodology: str = "",
    environment: str = "",
) -> Report:
    fails = [r for r in results if r.verdict == Verdict.FAIL]
    partial = [r for r in results if r.verdict == Verdict.PARTIAL]
    blockers = [r for r in results if r.verdict in BLOCKING_VERDICTS]
    verified = [r for r in results if r.verdict in VERIFIED_VERDICTS]
    coverage = len(verified) / len(results) if results else 0.0

    if not results:
        decision = Decision.HOLD
        summary = "Não foram produzidos resultados de teste."
    elif any(r.severity.lower() != "low" for r in fails):
        decision = Decision.REJECT
        noun = "funcionalidade falhou" if len(fails) == 1 else "funcionalidades falharam"
        summary = f"{len(fails)} {noun}; aprovação recusada."
    elif not verified:
        not_impl = [r for r in results if r.verdict == Verdict.NOT_IMPLEMENTED]
        if not_impl and len(not_impl) == len(results):
            decision = Decision.REJECT
            summary = "Nenhuma funcionalidade avaliada está implementada; aprovação recusada."
        else:
            decision = Decision.HOLD
            summary = "Nenhum requisito pôde ser verificado (cobertura 0%); requer revisão humana."
    elif partial or blockers or fails:
        decision = Decision.APPROVE_WITH_CONDITIONS
        parts: list[str] = []
        if fails:
            parts.append(f"{len(fails)} falha(s) de severidade baixa")
        if partial:
            parts.append(
                f"{len(partial)} " + ("item parcial" if len(partial) == 1 else "itens parciais")
            )
        if blockers:
            parts.append(
                f"{len(blockers)} "
                + (
                    "item bloqueado ou não implementado"
                    if len(blockers) == 1
                    else "itens bloqueados ou não implementados"
                )
            )
        summary = " e ".join(parts) + "; aprovação condicionada a correção."
    elif all(r.verdict == Verdict.PASS for r in results):
        decision = Decision.APPROVE
        summary = "Todas as funcionalidades descritas foram validadas com sucesso."
    else:
        decision = Decision.HOLD
        summary = "Resultado inconclusivo; requer revisão humana."

    if results and coverage < 1 and "cobertura 0%" not in summary.lower():
        summary += f" Cobertura verificável: {coverage:.0%}."

    recommendations: list[str] = []
    for result in fails:
        recommendations.append(f"Corrigir {result.case_id} — {result.title}: {result.reasoning}")
    for result in partial:
        recommendations.append(f"Completar {result.case_id} — {result.title}")
    for result in blockers:
        recommendations.append(f"Desbloquear ou implementar {result.case_id} — {result.title}")
    if results and coverage < 0.7:
        recommendations.append(
            f"Aumentar a cobertura de verificação automática ({coverage:.0%} dos itens verificados); "
            "fornecer passos executáveis ou critérios de aceitação verificáveis."
        )
    if decision == Decision.APPROVE and not recommendations:
        recommendations.append(
            "Manter a monitorização de regressão nas funcionalidades aprovadas."
        )

    return Report(
        run_id=run_id,
        system=system,
        decision=decision,
        summary=summary,
        results=results,
        recommendations=recommendations,
        methodology=methodology,
        environment=environment,
        coverage=coverage,
    )


def _environment() -> Environment:
    templates = project_root() / "app" / "templates"
    return Environment(
        loader=FileSystemLoader(str(templates)),
        autoescape=select_autoescape(["html"]),
    )


def render_html(report: Report, run_dir: Path) -> str:
    template = _environment().get_template("report.html.j2")
    counts: dict[str, int] = {"total": len(report.results)}
    for result in report.results:
        key = result.verdict.value
        counts[key] = counts.get(key, 0) + 1
    rendered = template.render(
        report=report, evidence_base=f"/runs/{report.run_id}", counts=counts
    )
    _atomic_write(run_dir / "report.html", rendered)
    _atomic_write(run_dir / "report.json", report.model_dump_json(indent=2))
    return rendered


def _footer(system: str) -> str:
    label = html.escape(system.upper())
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:8pt;font-weight:700;'
        'color:#0a2540;width:100%;text-align:center;padding:0 0 19pt 0;margin:0;">'
        f"{label}&nbsp;&nbsp;|&nbsp;&nbsp;RELATÓRIO DE GATEKEEPING — VALIDAÇÃO FUNCIONAL</div>"
    )


async def render_pdf(run_dir: Path) -> Path:
    from playwright.async_api import async_playwright

    lock_key = str(run_dir.resolve())
    lock = _pdf_locks.setdefault(lock_key, asyncio.Lock())
    async with lock:
        html_path = run_dir / "report.html"
        pdf_path = run_dir / "report.pdf"
        token = uuid4().hex[:8]
        source = run_dir / f"_report_pdf_{token}.html"
        tmp_pdf = run_dir / f"_report_{token}.pdf"
        raw = html_path.read_text(encoding="utf-8").replace(
            f'src="/runs/{run_dir.name}/', 'src="./'
        )
        system = "Gatekeeper"
        report_json = run_dir / "report.json"
        if report_json.exists():
            try:
                system = str(
                    json.loads(report_json.read_text(encoding="utf-8")).get("system") or system
                )
            except (ValueError, OSError):
                pass
        source.write_text(raw, encoding="utf-8")
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page()
                    await page.goto(source.as_uri())
                    await page.wait_for_timeout(400)
                    await page.pdf(
                        path=str(tmp_pdf),
                        format="Letter",
                        print_background=True,
                        display_header_footer=True,
                        header_template="<div></div>",
                        footer_template=_footer(system),
                        margin={
                            "top": "0.68in",
                            "bottom": "0.69in",
                            "left": "0.72in",
                            "right": "0.72in",
                        },
                    )
                finally:
                    await browser.close()
            os.replace(tmp_pdf, pdf_path)
        finally:
            source.unlink(missing_ok=True)
            tmp_pdf.unlink(missing_ok=True)
        return pdf_path
