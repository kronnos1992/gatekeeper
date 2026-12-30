from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.Models.config import SystemConfig, load_env, validate_target_url
from app.Models.domain import Evidence, ExtraCheck, RunStatus, StepType, TestCase, TestResult, Verdict
from app.Services.llm import LLMClient
from app.Services.pipeline.executor import Executor
from app.Services.pipeline.ingest import (
    _significant_tokens,
    augment_cases_with_routes,
    build_cases,
    extract_text,
    match_module,
    module_statuses,
    normalize,
)
from app.Services.pipeline.judge import VERIFICATION_STEPS, judge_case
from app.Services.pipeline.report import build_report, render_html, render_pdf
from app.Services.storage import RunStore

logger = logging.getLogger(__name__)

_cancellations: dict[str, asyncio.Event] = {}
_tasks: dict[str, asyncio.Task[object]] = {}
_run_semaphore: asyncio.Semaphore | None = None


class RunCancelled(Exception):
    pass


def request_cancel(run_id: str) -> None:
    _cancellations.setdefault(run_id, asyncio.Event()).set()
    task = _tasks.get(run_id)
    if task is not None and not task.done():
        task.cancel()


def _check_cancel(run_id: str) -> None:
    event = _cancellations.get(run_id)
    if event is not None and event.is_set():
        raise RunCancelled()


def _get_semaphore() -> asyncio.Semaphore:
    global _run_semaphore
    if _run_semaphore is None:
        _run_semaphore = asyncio.Semaphore(max(1, load_env().max_concurrent_runs))
    return _run_semaphore


async def _update(store: RunStore, run_id: str, **changes: object) -> None:
    _check_cancel(run_id)
    await store.update(run_id, **changes)


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return text or "root"


def _finding_result(index: int, finding: dict[str, object]) -> TestResult:
    path = str(finding.get("path") or "/")
    label = str(finding.get("label") or path)
    rendered = bool(finding.get("rendered"))
    em_breve = bool(finding.get("em_breve"))
    api_error = bool(finding.get("api_error"))
    load_s = float(finding.get("load_s") or 0.0)
    nav_err = str(finding.get("nav_err") or "")
    snippet = str(finding.get("snippet") or "")

    if em_breve:
        verdict, confidence = Verdict.NOT_IMPLEMENTED, 0.9
        reason = "Funcionalidade assinalada como «Em breve» na interface; não disponível para uso."
    elif not rendered:
        verdict = Verdict.FAIL
        confidence = 0.85
        reason = (
            f"Página não renderiza conteúdo ({nav_err or 'sem conteúdo'}) após carregamento. "
            "Módulo exposto no menu mas inoperacional."
        )
    elif api_error:
        verdict, confidence = Verdict.FAIL, 0.8
        reason = "Página renderiza mas as chamadas de API associadas devolvem erro."
    else:
        verdict, confidence = Verdict.PASS, 0.85
        reason = f"Página renderiza e a API responde; carregada em {load_s:.1f} s."

    evidence = []
    if finding.get("evidence"):
        evidence.append(Evidence(kind="screenshot", path=str(finding["evidence"]), note="estado da pagina"))

    module = str(finding.get("module") or "")
    prefix = f"Módulo {module}: " if module else ""
    finding["verdict"] = verdict
    return TestResult(
        case_id=f"UI-{index:02d}",
        title=f"{label} ({path})",
        verdict=verdict,
        confidence=confidence,
        severity="high" if verdict in (Verdict.FAIL, Verdict.NOT_IMPLEMENTED) else "medium",
        reasoning=f"{prefix}{reason} Rota {path}; API: {', '.join(finding.get('api') or []) or 'nenhuma'}. {snippet[:160]}",
        evidence=evidence,
    )


def _perf_result(findings: list[dict[str, object]], nfr: float) -> TestResult:
    loads = [(float(f.get("load_s") or 0.0), str(f.get("path") or "/")) for f in findings]
    if not loads:
        return TestResult(
            case_id="NFR-01",
            title=f"Desempenho (alvo < {nfr:.1f} s)",
            verdict=Verdict.UNVERIFIABLE,
            confidence=0.3,
            severity="high",
            reasoning="Sem navegações medidas.",
        )
    worst, worst_path = max(loads)
    average = sum(v for v, _ in loads) / len(loads)
    over = [p for v, p in loads if v > nfr]
    verdict = Verdict.PASS if worst <= nfr else Verdict.FAIL
    return TestResult(
        case_id="NFR-01",
        title=f"Desempenho das páginas (alvo < {nfr:.1f} s)",
        verdict=verdict,
        confidence=0.8,
        severity="high",
        reasoning=(
            f"Tempo máximo {worst:.1f} s em {worst_path}; média {average:.1f} s; "
            f"{len(over)} de {len(loads)} paginas acima do alvo."
        ),
    )


def _check_result(check: ExtraCheck, outcome: dict[str, object]) -> TestResult:
    evidence = [
        Evidence(kind="screenshot", path=str(p), note="verificação")
        for p in (outcome.get("evidence") or [])
    ]
    if check.kind == "manual":
        reasoning = check.note
    else:
        reasoning = f"{outcome.get('detail')}. {check.note}".strip()
    return TestResult(
        case_id=check.id,
        title=check.title,
        verdict=outcome.get("verdict", Verdict.UNVERIFIABLE),  # type: ignore[arg-type]
        confidence=0.85 if check.kind != "manual" else 0.7,
        severity=check.severity,
        reasoning=reasoning,
        evidence=evidence,
    )


def _case_is_executable(case: TestCase) -> bool:
    return any(
        step.type.value not in ("goto", "wait") or step.target.strip()
        for step in case.steps
    )


def _is_pure_api_case(case: TestCase) -> bool:
    if not case.steps:
        return False
    return all(step.type in (StepType.API_CALL, StepType.ASSERT_JSON, StepType.WAIT) for step in case.steps)


def _match_finding(case: TestCase, findings: list[dict[str, object]], modules: list[tuple[str, str]]) -> dict[str, object] | None:
    if case.route_hint:
        hint = case.route_hint.strip().lower()
        for finding in findings:
            path = str(finding.get("path") or "").lower()
            if path and (path == hint or hint in path):
                return finding
    module = match_module(case.title, modules)
    if module:
        for finding in findings:
            if finding.get("module") == module:
                return finding
    tokens = _significant_tokens(case.title)
    if not tokens:
        return None
    best: dict[str, object] | None = None
    best_score = 0
    for finding in findings:
        label = str(finding.get("label") or finding.get("path") or "")
        score = len(tokens & _significant_tokens(label))
        if score > best_score:
            best, best_score = finding, score
    return best if best_score > 0 else None


async def _run_agent_and_build_result(
    case: TestCase,
    executor: Executor,
    llm: LLMClient,
    activities_text: str,
    base_evidence: list[Evidence],
    note: str,
    max_steps: int,
    allow_mutations: bool,
    routes: list[dict[str, str]],
    start_path: str = "",
    unique_tag: str = "",
) -> TestResult:
    if start_path:
        try:
            await executor.page.goto(executor._url(start_path), wait_until="domcontentloaded")  # type: ignore[attr-defined]
            await executor._idle(timeout=4000)  # type: ignore[attr-defined]
        except Exception:
            pass
    outcomes, case_evidence, observed, agent_final = await executor.run_agent_case(
        case,
        llm,
        max_steps=max_steps,
        allow_mutations=allow_mutations,
        routes=routes,
        unique_tag=unique_tag,
    )
    evidence = case_evidence + base_evidence
    if agent_final and agent_final.get("verdict"):
        verdict = Verdict(str(agent_final["verdict"]))
        reasoning = str(agent_final.get("reasoning") or "")
        has_assert = any(o.step_type in VERIFICATION_STEPS and o.ok for o in outcomes)
        confidence = 0.85 if (verdict == Verdict.PASS and has_assert) else (0.7 if verdict == Verdict.PASS else 0.65)
        return TestResult(
            case_id=case.id,
            title=case.title,
            verdict=verdict,
            confidence=confidence,
            severity=case.priority,
            reasoning=note + reasoning,
            evidence=evidence,
            outcomes=outcomes,
        )
    result = await judge_case(case, outcomes, evidence, observed, llm, activities_text)
    return result.model_copy(update={"reasoning": note + result.reasoning})


async def _evaluate_crawl_cases(
    run_id: str,
    store: RunStore,
    executor: Executor,
    cases: list[TestCase],
    findings: list[dict[str, object]],
    modules: list[tuple[str, str]],
    llm: LLMClient,
    activities_text: str,
    agentic: bool = False,
    agent_max_steps: int = 12,
    allow_mutations: bool = True,
    agent_max_cases: int = 12,
    routes: list[dict[str, str]] | None = None,
    existing_results: list[TestResult] | None = None,
    unique_tag: str = "",
) -> list[TestResult]:
    """Avalia os requisitos extraídos dos PDFs mesmo quando a navegação é por crawl.

    - passos executáveis explícitos -> execução determinística
    - sem passos executáveis mas LLM disponível e agentic ativo -> agente que tenta
      REALMENTE executar a funcionalidade (ex.: criar registo) e confirmar o efeito
    - caso contrário -> UNVERIFIABLE (não aprovamos por screenshot/navegação)
    """
    results: list[TestResult] = []
    available_routes = routes if routes is not None else [
        {"path": str(f.get("path") or ""), "label": str(f.get("label") or "")}
        for f in findings
        if f.get("path")
    ]
    agent_runs = 0
    total = len(cases) or 1
    for index, case in enumerate(cases, start=1):
        await _update(
            store,
            run_id,
            progress=40 + int(20 * (index - 1) / total),
            message=f"A validar requisito {case.id}: {case.title}",
        )
        matched = _match_finding(case, findings, modules)
        evidence: list[Evidence] = []
        if matched and matched.get("evidence"):
            evidence.append(
                Evidence(kind="screenshot", path=str(matched["evidence"]), note="página associada")
            )
        note = ""
        if matched:
            note = f"Página associada: {matched.get('label')} ({matched.get('path')}). "
        known_paths = {r["path"] for r in available_routes if r.get("path")}
        use_agent = (
            agentic
            and llm.available()
            and not _is_pure_api_case(case)
            and agent_runs < max(1, agent_max_cases)
        )
        matched_verdict = matched.get("verdict") if matched else None
        if matched and matched_verdict is None:
            if matched.get("em_breve"):
                matched_verdict = Verdict.NOT_IMPLEMENTED
            elif matched.get("rendered") is False or matched.get("api_error"):
                matched_verdict = Verdict.FAIL

        if _is_pure_api_case(case) or (not use_agent and _case_is_executable(case)):
            outcomes, case_evidence, observed = await executor.run_case(case)
            result = await judge_case(case, outcomes, case_evidence, observed, llm, activities_text)
            evidence = result.evidence + evidence
            result = result.model_copy(update={"evidence": evidence, "reasoning": note + result.reasoning})
        elif matched and matched_verdict in (Verdict.FAIL, Verdict.NOT_IMPLEMENTED):
            verdict = Verdict(matched_verdict)
            confidence = 0.7
            reason = "Página associada apresenta falha ou não está implementada."
            result = TestResult(
                case_id=case.id,
                title=case.title,
                verdict=verdict,
                confidence=confidence,
                severity=case.priority,
                reasoning=note + reason,
                evidence=evidence,
            )
        elif use_agent:
            agent_runs += 1
            candidate_hint = case.route_hint.strip() if case.route_hint else ""
            if candidate_hint and known_paths and candidate_hint not in known_paths:
                candidate_hint = ""
            start_path = str(
                (matched.get("path") if matched and matched.get("path") else "")
                or candidate_hint
                or ""
            )
            result = await _run_agent_and_build_result(
                case=case,
                executor=executor,
                llm=llm,
                activities_text=activities_text,
                base_evidence=evidence,
                note=note,
                max_steps=agent_max_steps,
                allow_mutations=allow_mutations,
                routes=available_routes,
                start_path=start_path,
                unique_tag=unique_tag,
            )
        else:
            verdict, confidence = Verdict.UNVERIFIABLE, 0.3
            reason = (
                "Requisito sem passos executáveis nem asserções; não é possível confirmar "
                "o comportamento apenas pela navegação da interface."
            )
            if agentic and llm.available() and agent_runs >= max(1, agent_max_cases):
                reason += f" (limite de {agent_max_cases} casos agentivos atingido)"
            result = TestResult(
                case_id=case.id,
                title=case.title,
                verdict=verdict,
                confidence=confidence,
                severity=case.priority,
                reasoning=note + reason,
                evidence=evidence,
            )
        results.append(result)
        await _update(store, run_id, results=(existing_results or []) + results)
    return results


async def _security_probe(config: SystemConfig, allow_private: bool = False) -> TestResult:
    base = (config.api_base or config.base_url).rstrip("/")
    url = f"{base}/{config.auth_probe_path.lstrip('/')}"
    try:
        validate_target_url(url, allow_private=allow_private)
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.get(url)
        status = response.status_code
    except Exception as exc:
        return TestResult(
            case_id="SEC-01",
            title="Proteção de endpoints sem autenticação",
            verdict=Verdict.UNVERIFIABLE,
            confidence=0.3,
            severity="high",
            reasoning=f"Não foi possível sondar {url}: {exc}",
        )
    if status in (401, 403):
        verdict, confidence = Verdict.PASS, 0.95
        reason = f"GET {url} sem token devolve {status}; endpoint protegido."
    elif status == 404:
        verdict, confidence = Verdict.UNVERIFIABLE, 0.4
        reason = f"GET {url} devolve 404; caminho de sonda inexistente."
    else:
        verdict, confidence = Verdict.FAIL, 0.9
        reason = f"GET {url} sem token devolve {status}; acesso indevido possível."
    return TestResult(
        case_id="SEC-01",
        title="Proteção de endpoints sem autenticação",
        verdict=verdict,
        confidence=confidence,
        severity="high",
        reasoning=reason,
    )


async def run_pipeline(
    run_id: str,
    requirements_path: Path,
    activities_path: Path,
    config: SystemConfig,
    username: str,
    password: str,
    totp: str,
    store: RunStore,
    status_filter: str = "",
) -> None:
    env = load_env()
    llm = LLMClient(providers=[p.model_dump() for p in env.llm_providers] or None,
                    api_key=env.llm_api_key, model=env.llm_model, base_url=env.llm_base_url)
    import uuid

    run_tag = str(int(uuid.uuid4().hex[:6], 16) % 9000 + 1000)
    run_dir = store.run_dir(run_id)
    started = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    scope_note = ""
    current_task = asyncio.current_task()
    if current_task is not None:
        _tasks[run_id] = current_task
    try:
        async with _get_semaphore():
            _check_cancel(run_id)
            initial_state = await store.get(run_id)
            req_ref = (
                initial_state.requirements_name
                if initial_state and initial_state.requirements_name
                else Path(requirements_path).name
            )
            act_ref = (
                initial_state.activities_name
                if initial_state and initial_state.activities_name
                else Path(activities_path).name
            )
            await _update(store, run_id, status=RunStatus.INGESTING, progress=5, message="A ler os PDFs...")
            activities_text = await asyncio.to_thread(extract_text, activities_path)
            modules = module_statuses(activities_text)
            filter_norm = normalize(status_filter) if status_filter.strip() else ""
            selected = [
                name for name, status in modules if filter_norm and filter_norm in normalize(status)
            ]
            cases: list[TestCase] = []
            if not (config.agentic and llm.available()):
                cases = await build_cases(requirements_path, llm, activities_text=activities_text)
                await _update(
                    store,
                    run_id,
                    cases=cases,
                    progress=15,
                    message=f"{len(cases)} funcionalidade(s) extraída(s)",
                )

            results: list[TestResult] = []
            async with Executor(
                config,
                run_dir,
                username,
                password,
                totp,
                allow_private=env.allow_private_targets,
                cancel_check=lambda: _check_cancel(run_id),
            ) as executor:
                await _update(store, run_id, status=RunStatus.EXECUTING, progress=18, message="A autenticar...")
                await executor.login()
                _check_cancel(run_id)
                all_routes = await executor.discover_links() if hasattr(executor, "discover_links") else []

                if config.agentic and llm.available():
                    await _update(
                        store,
                        run_id,
                        progress=22,
                        message=f"A planear testes com {len(all_routes)} rota(s) descoberta(s)...",
                    )
                    cases = await build_cases(
                        requirements_path,
                        llm,
                        activities_text=activities_text,
                        routes=all_routes,
                    )
                    cases = augment_cases_with_routes(cases, all_routes)
                    await _update(
                        store,
                        run_id,
                        cases=cases,
                        progress=24,
                        message=f"{len(cases)} funcionalidade(s) planeada(s)",
                    )

                if config.crawl:
                    await _update(store, run_id, progress=25, message="A descobrir módulos e navegar...")
                    findings = await executor.crawl(config.max_pages, config.nfr_max_seconds)
                    if filter_norm and modules:
                        selected_set = set(selected)
                        scoped = []
                        for finding in findings:
                            module = match_module(
                                str(finding.get("label") or finding.get("path") or ""), modules
                            )
                            finding["module"] = module or ""
                            if module in selected_set:
                                scoped.append(finding)
                        findings = scoped
                        scope_note = (
                            f"Âmbito filtrado por estado '{status_filter.strip()}': "
                            f"{len(selected_set)} módulo(s) ({', '.join(selected) or 'nenhum'})."
                        )
                    await _update(
                        store,
                        run_id,
                        progress=35,
                        message=f"{len(findings)} módulo(s) no âmbito",
                    )
                    for index, finding in enumerate(findings, start=1):
                        results.append(_finding_result(index, finding))
                    if findings:
                        results.append(_perf_result(findings, config.nfr_max_seconds))
                    await _update(store, run_id, results=results)

                    if filter_norm and modules:
                        selected_set = set(selected)
                        cases = [
                            case for case in cases
                            if match_module(case.title, modules) in selected_set
                        ]
                    results.extend(
                        await _evaluate_crawl_cases(
                            run_id,
                            store,
                            executor,
                            cases,
                            findings,
                            modules,
                            llm,
                            activities_text,
                            agentic=config.agentic,
                            agent_max_steps=config.agent_max_steps,
                            allow_mutations=config.allow_mutations,
                            agent_max_cases=config.agent_max_cases,
                            routes=all_routes,
                            existing_results=results,
                            unique_tag=run_tag,
                        )
                    )

                    total = len(config.extra_checks) or 1
                    for index, check in enumerate(config.extra_checks, start=1):
                        await _update(
                            store,
                            run_id,
                            progress=60 + int(20 * (index - 1) / total),
                            message=f"A verificar {check.id}: {check.title}",
                        )
                        outcome = await executor.evaluate_check(check)
                        results.append(_check_result(check, outcome))
                        await _update(store, run_id, results=results)

                    if config.auth_probe_path:
                        _check_cancel(run_id)
                        results.append(await _security_probe(config, env.allow_private_targets))
                        await _update(store, run_id, results=results)
                else:
                    if filter_norm and modules:
                        selected_set = set(selected)
                        cases = [
                            case for case in cases if match_module(case.title, modules) in selected_set
                        ]
                        scope_note = (
                            f"Âmbito filtrado por estado '{status_filter.strip()}': "
                            f"{len(selected_set)} módulo(s) ({', '.join(selected) or 'nenhum'})."
                        )
                    total = len(cases) or 1
                    agent_runs = 0
                    for index, case in enumerate(cases, start=1):
                        await _update(
                            store,
                            run_id,
                            status=RunStatus.EXECUTING,
                            progress=25 + int(55 * (index - 1) / total),
                            message=f"A testar {case.id}: {case.title}",
                        )
                        if (
                            config.agentic
                            and llm.available()
                            and not _is_pure_api_case(case)
                            and agent_runs < max(1, config.agent_max_cases)
                        ):
                            agent_runs += 1
                            known_paths = {r["path"] for r in all_routes if r.get("path")}
                            start_path = case.route_hint.strip() if case.route_hint else ""
                            if start_path and known_paths and start_path not in known_paths:
                                start_path = ""
                            result = await _run_agent_and_build_result(
                                case=case,
                                executor=executor,
                                llm=llm,
                                activities_text=activities_text,
                                base_evidence=[],
                                note="",
                                max_steps=config.agent_max_steps,
                                allow_mutations=config.allow_mutations,
                                routes=all_routes,
                                start_path=start_path,
                                unique_tag=run_tag,
                            )
                        else:
                            outcomes, evidence, observed = await executor.run_case(case)
                            result = await judge_case(case, outcomes, evidence, observed, llm, activities_text)
                        results.append(result)
                        await _update(store, run_id, results=results)

            await _update(store, run_id, status=RunStatus.JUDGING, progress=85, message="A consolidar vereditos...")
            if config.crawl:
                methodology = (
                    "Execução autenticada em ambiente real: autenticação, descoberta e navegação pelos "
                    "módulos da interface, verificação das chamadas de API associadas, medição de tempos "
                    "de carregamento, validação dos requisitos extraídos do documento, captura de "
                    "evidência e verificação de controlo de acesso. "
                    "Para requisitos sem passos executáveis, quando agentic está ativo e há LLM, "
                    "um agente tenta executar a funcionalidade (ex.: criar/registar) e só confirma "
                    "PASS com evidência observada do efeito (UI/listagem ou confirmação via API); "
                    "navegação/screenshot isolados não constituem prova de funcionamento."
                )
            else:
                methodology = (
                    "Execução autenticada dos casos de teste extraídos do documento de requisitos, "
                    "com verificação passo a passo, captura de evidência e emissão de veredito por "
                    "critérios determinísticos e revisão assistida."
                )
            if scope_note:
                methodology += " " + scope_note
            elif filter_norm and not modules:
                methodology += (
                    f" Filtro de estado '{status_filter.strip()}' não aplicado: tabela de estados "
                    "não encontrada no documento de atividades."
                )
            if llm.available() and llm.last_error:
                methodology += (
                    f" Aviso: o assistente LLM apresentou erro ({llm.last_error}) e parte da "
                    "avaliação recorreu a critérios determinísticos."
                )
            report = build_report(
                run_id, config.name, results, methodology=methodology, environment=config.base_url
            )
            report.requirements_ref = req_ref
            report.activities_ref = act_ref
            report.executed_at = started
            await _update(store, run_id, status=RunStatus.REPORTING, progress=92, message="A gerar relatório...")
            await asyncio.to_thread(render_html, report, run_dir)
            pdf_note = ""
            try:
                await render_pdf(run_dir)
            except Exception as exc:
                logger.error("Falha ao gerar PDF da execução %s: %s", run_id, exc)
                pdf_note = " (PDF indisponível)"
            await _update(
                store,
                run_id,
                status=RunStatus.DONE,
                progress=100,
                message="Concluído" + pdf_note,
                report=report,
            )
            if env.max_runs > 0:
                await store.prune(env.max_runs)
    except (RunCancelled, asyncio.CancelledError):
        await store.update(
            run_id, status=RunStatus.FAILED, message="Cancelada", error="Cancelada pelo utilizador"
        )
    except Exception as exc:
        logger.exception("Falha na execução %s", run_id)
        await store.update(run_id, status=RunStatus.FAILED, error=str(exc), message="Falhou")
    finally:
        _tasks.pop(run_id, None)
        _cancellations.pop(run_id, None)
        await llm.close()
