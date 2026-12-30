import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.Models.config import SystemConfig
from app.Models.domain import Step, StepType, TestCase, TestResult, Verdict
from app.Services.pipeline.executor import Executor
from app.Services.pipeline.report import build_report, render_html


def test_step_and_testcase_coercion():
    case = TestCase.model_validate(
        {
            "id": "TC-01",
            "title": "Registar ano lectivo",
            "priority": "Alta",
            "steps": [
                {"type": "goto", "target": "/academico/anos-lectivos", "method": "", "body": ""},
                {"type": "api_call", "target": "/api/years", "method": "post", "body": '{"name":"2027"}'},
            ],
        }
    )
    assert case.priority == "high"
    assert case.steps[0].body is None
    assert case.steps[0].method == "GET"
    assert case.steps[1].method == "POST"
    assert case.steps[1].body == {"name": "2027"}


def test_perform_agent_action_blocks_mutations_and_handles_errors(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com", api_base="https://alvo.exemplo.com/api")
    ex = Executor(cfg, tmp_path, "u", "p")

    class DummyHTTP:
        async def request(self, *args, **kwargs):
            raise AssertionError("não deveria chamar HTTP quando mutação está bloqueada")

    ex._http = DummyHTTP()  # type: ignore[assignment]
    ok, detail = asyncio.run(
        ex._perform_agent_action(
            {"type": "api_call", "method": "POST", "path": "/academic-years", "body": {"name": "X"}},
            allow_mutations=False,
        )
    )
    assert not ok
    assert "bloqueada" in detail

    # Missing page / selector error is caught instead of crashing
    ok_err, detail_err = asyncio.run(ex._perform_agent_action({"type": "click", "ref": "e999"}))
    assert not ok_err
    assert "erro" in detail_err


def test_agent_downgrades_pass_without_confirmation(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")

    class FakePage:
        url = "https://alvo.exemplo.com/academico/anos-lectivos"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Anos", "hasModal": False, "heads": [], "alerts": [], "main": "lista", "elements": []}

        async def title(self):
            return "Anos"

        async def inner_text(self, sel):
            return "lista"

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class NaiveLLM:
        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            return {"type": "done", "verdict": "PASS", "reasoning": "Vi a pagina"}

    ex.page = FakePage()
    case = TestCase(id="TC-01", title="Registar ano lectivo", expected="Cria ano lectivo")
    outcomes, evidence, _, final = asyncio.run(ex.run_agent_case(case, NaiveLLM(), max_steps=3))
    assert final is not None
    assert final["verdict"] == "UNVERIFIABLE"
    assert "rebaixado" in final["reasoning"]
    assert evidence


def _start_academic_year_app():
    records: list[dict[str, str]] = [{"name": "2025/2026", "start": "2025-09-01", "status": "Ativo"}]

    html_page = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Anos Lectivos</title></head>
<body>
  <nav>
    <a href="/dashboard">Dashboard</a>
    <a href="/academico/anos-lectivos">Anos Lectivos</a>
  </nav>
  <main>
    <h1>Gestão de Anos Lectivos</h1>
    <button id="btn-new" type="button" onclick="document.getElementById('modal').style.display='block'">
      Novo Ano Lectivo
    </button>
    <div id="toast" role="status" style="display:none"></div>
    <table id="years-table">
      <thead><tr><th>Designação</th><th>Início</th><th>Estado</th></tr></thead>
      <tbody id="tbody"></tbody>
    </table>
  </main>
  <div id="modal" role="dialog" aria-modal="true" style="display:none; position:fixed; top:20px; left:20px; background:#fff; padding:20px; border:1px solid #000;">
    <h2>Criar Ano Lectivo</h2>
    <label for="f-name">Designação</label>
    <input id="f-name" name="name" type="text" required />
    <label for="f-start">Data de Início</label>
    <input id="f-start" name="start" type="date" required />
    <label for="f-status">Estado</label>
    <select id="f-status" name="status">
      <option value="Planeado">Planeado</option>
      <option value="Ativo">Ativo</option>
    </select>
    <button id="btn-save" type="button" onclick="saveYear()">Guardar</button>
  </div>
  <script>
    async function loadYears() {
      const res = await fetch('/api/academic-years');
      const data = await res.json();
      const tbody = document.getElementById('tbody');
      tbody.innerHTML = data.items.map(r => `<tr><td>${r.name}</td><td>${r.start}</td><td>${r.status}</td></tr>`).join('');
    }
    async function saveYear() {
      const payload = {
        name: document.getElementById('f-name').value,
        start: document.getElementById('f-start').value,
        status: document.getElementById('f-status').value,
      };
      const res = await fetch('/api/academic-years', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        document.getElementById('modal').style.display = 'none';
        const toast = document.getElementById('toast');
        toast.textContent = 'Ano lectivo registado com sucesso';
        toast.style.display = 'block';
        await loadYears();
      }
    }
    loadYears();
  </script>
</body>
</html>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return None

        def do_GET(self):
            if self.path == "/api/academic-years":
                body = json.dumps({"items": records}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            body = html_page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path == "/api/academic-years":
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                records.append(payload)
                body = json.dumps({"id": len(records), **payload}).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", records


def test_real_playwright_agent_registers_academic_year(tmp_path):
    server, base_url, records = _start_academic_year_app()
    try:
        class ScriptedAgentLLM:
            def __init__(self) -> None:
                self.step = 0

            def available(self) -> bool:
                return True

            async def plan_agent_action(
                self,
                case_title,
                expected,
                acceptance,
                snapshot,
                history,
                remaining,
                **kwargs,
            ):
                elements = snapshot.get("elements", [])
                by_label = {e["label"].lower(): e["ref"] for e in elements}
                self.step += 1
                if not snapshot.get("hasModal") and self.step == 1:
                    return {"type": "click", "ref": by_label["novo ano lectivo"]}
                if snapshot.get("hasModal"):
                    if not any(h["action"].get("type") == "fill" and h["action"].get("value") == "GKTEST 2099/2100" for h in history):
                        return {"type": "fill", "ref": by_label["designação"], "value": "GKTEST 2099/2100"}
                    if not any(h["action"].get("value") == "2099-09-01" for h in history):
                        return {"type": "fill", "ref": by_label["data de início"], "value": "2099-09-01"}
                    if not any(h["action"].get("type") == "select" for h in history):
                        return {"type": "select", "ref": by_label["estado"], "value": "Planeado"}
                    return {"type": "click", "ref": by_label["guardar"]}
                if not any(h["action"].get("type") == "assert_text" for h in history):
                    return {"type": "assert_text", "text": "GKTEST 2099/2100"}
                return {
                    "type": "done",
                    "verdict": "PASS",
                    "reasoning": "Ano lectivo GKTEST 2099/2100 criado via UI e confirmado na tabela.",
                }

        async def flow():
            cfg = SystemConfig(base_url=base_url, api_base=f"{base_url}/api")
            case = TestCase(
                id="TC-ANO",
                title="Registar novo ano lectivo",
                route_hint="/academico/anos-lectivos",
                mutates_data=True,
                expected="Novo ano lectivo criado e visível na listagem",
            )
            async with Executor(cfg, tmp_path, "", "", allow_private=True) as ex:
                await ex.page.goto(f"{base_url}/academico/anos-lectivos", wait_until="domcontentloaded")
                await ex._idle(timeout=3000)
                outcomes, evidence, _, final = await ex.run_agent_case(
                    case, ScriptedAgentLLM(), max_steps=10, allow_mutations=True
                )
            return outcomes, evidence, final

        outcomes, evidence, final = asyncio.run(flow())
        assert final is not None
        assert final["verdict"] == "PASS"
        assert any(r["name"] == "GKTEST 2099/2100" and r["status"] == "Planeado" for r in records)
        assert any("POST /api/academic-years 201" in o.detail for o in outcomes)
        assert len(evidence) >= 2

        report = build_report(
            "run-ano",
            "Sistema Teste",
            [
                TestResult(
                    case_id="TC-ANO",
                    title="Registar novo ano lectivo",
                    verdict=Verdict.PASS,
                    confidence=0.9,
                    reasoning=str(final["reasoning"]),
                    evidence=evidence,
                    outcomes=outcomes,
                )
            ],
        )
        html = render_html(report, tmp_path)
        assert "Passos executados" in html
        assert "GKTEST 2099/2100" in html
    finally:
        server.shutdown()


def test_api_url_does_not_duplicate_prefix(tmp_path):
    cfg = SystemConfig(
        base_url="https://app.exemplo.com",
        api_base="https://app.exemplo.com/api/v1",
    )
    ex = Executor(cfg, tmp_path, "", "")
    assert ex._api_url("/api/v1/debts/overview") == "https://app.exemplo.com/api/v1/debts/overview"
    assert ex._api_url("debts/overview") == "https://app.exemplo.com/api/v1/debts/overview"


def test_match_finding_ignores_stopwords_like_de():
    from app.Services.pipeline.runner import _match_finding

    findings = [
        {"path": "/financeiro/metodos", "label": "Métodos de pagamento"},
        {"path": "/responsaveis/lista", "label": "Encarregados"},
    ]
    case = TestCase(id="TC-05", title="Registar novo encarregado de educação")
    matched = _match_finding(case, findings, [])
    assert matched is not None
    assert matched["path"] == "/responsaveis/lista"

    other = TestCase(id="TC-01", title="Submeter pedido de orçamento")
    assert _match_finding(other, findings, []) is None


def test_plan_agent_action_accepts_unwrapped_action():
    from types import SimpleNamespace
    from app.Services.llm import LLMClient

    async def fake_post(url: str, json: dict):
        return SimpleNamespace(
            status_code=200,
            headers={},
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": '{"type": "click", "ref": "e3"}'}}]},
        )

    client = LLMClient("k", "gpt-4o-mini", "https://api.openai.com/v1")
    client._client.post = fake_post  # type: ignore[method-assign]
    action = asyncio.run(client.plan_agent_action("Caso", "Esp", [], {}, [], 5))
    assert action == {"type": "click", "ref": "e3"}


def test_agentic_mode_uses_agent_even_if_llm_included_guessed_ui_steps(tmp_path):
    from app.Services.pipeline import runner
    from app.Services.storage import RunStore

    store = RunStore(tmp_path)
    agent_called = []

    class FakeExec:
        page = None

        async def run_case(self, case):
            raise AssertionError("não deveria usar executor estático para caso UI em modo agentic")

        async def run_agent_case(self, case, llm, max_steps=12, allow_mutations=True, routes=None, unique_tag=""):
            agent_called.append((case.id, routes))
            return [], [], "obs", {"verdict": "PASS", "reasoning": "Criado pelo agente"}

    class FakeLLM:
        def available(self) -> bool:
            return True

    async def flow():
        state = await store.create("req.pdf", "act.pdf")
        case = TestCase(
            id="TC-003",
            title="Registar novo ano lectivo",
            route_hint="/academico/anos-lectivos",
            steps=[Step(type=StepType.CLICK, target="button#novo-ano")],
        )
        findings = [{"path": "/academico/anos-lectivos", "label": "Anos Lectivos", "rendered": True}]
        results = await runner._evaluate_crawl_cases(
            state.id,
            store,
            FakeExec(),
            [case],
            findings,
            [],
            FakeLLM(),
            "",
            agentic=True,
            allow_mutations=True,
        )
        assert agent_called
        assert results[0].verdict == Verdict.PASS

    asyncio.run(flow())


def test_agent_retries_once_and_does_not_false_fail_on_llm_none(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakePage:
        url = "https://alvo.exemplo.com/faturas"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Faturas", "hasModal": False, "heads": [], "alerts": [], "main": "Faturas", "elements": []}

        async def title(self):
            return "Faturas"

        async def inner_text(self, sel):
            return "Faturas"

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class FlakyLLM:
        def __init__(self) -> None:
            self.calls = 0

        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            self.calls += 1
            return None

    ex.page = FakePage()
    llm = FlakyLLM()
    case = TestCase(id="TC-FLAKY", title="Consultar mensalidades", expected="Ver mensalidades")
    _, _, _, final = asyncio.run(ex.run_agent_case(case, llm, max_steps=3))
    assert llm.calls == 2
    assert final is not None
    assert final["verdict"] == "UNVERIFIABLE"


def test_number_input_sanitizes_gktest_prefix(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")
    filled: list[str] = []

    class FakeLocator:
        @property
        def first(self):
            return self

        async def scroll_into_view_if_needed(self, timeout=5000):
            return None

        async def evaluate(self, script):
            return "input" if "tagName" in script else "number"

        async def fill(self, value, timeout=10000):
            filled.append(value)

    class FakePage:
        def locator(self, sel):
            return FakeLocator()

    ex.page = FakePage()
    ok, detail = asyncio.run(ex._perform_agent_action({"type": "fill", "ref": "e5", "value": "GKTEST 15,5"}))
    assert ok
    assert filled == ["15.5"]
    assert "15.5" in detail


def test_fill_form_executes_multiple_fields_in_one_step(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")
    recorded: list[tuple[str, str]] = []

    class FakeLocator:
        def __init__(self, sel: str) -> None:
            self.sel = sel

        @property
        def first(self):
            return self

        async def scroll_into_view_if_needed(self, timeout=5000):
            return None

        async def evaluate(self, script):
            if "e2" in self.sel:
                return "select" if "tagName" in script else ""
            return "input" if "tagName" in script else "text"

        async def fill(self, value, timeout=10000):
            recorded.append((self.sel, value))

        async def select_option(self, label=None, value=None, timeout=8000):
            recorded.append((self.sel, str(label or value)))

    class FakePage:
        def locator(self, sel):
            return FakeLocator(sel)

    ex.page = FakePage()
    ok, detail = asyncio.run(
        ex._perform_agent_action(
            {
                "type": "fill_form",
                "fields": [
                    {"ref": "e1", "value": "GKTEST A1B2"},
                    {"ref": "e2", "value": "Ativo", "kind": "select"},
                ],
            }
        )
    )
    assert ok
    assert "2/2" in detail
    assert recorded == [("[data-gk='e1']", "GKTEST A1B2"), ("[data-gk='e2']", "Ativo")]


def test_agent_accepts_pass_when_post_201_occurred_anywhere_in_case(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakePage:
        url = "https://alvo.exemplo.com/rotas/lista"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Rotas", "hasModal": False, "heads": [], "alerts": [], "main": "GKTEST Rota", "elements": []}

        async def title(self):
            return "Rotas"

        async def inner_text(self, sel):
            return "GKTEST Rota"

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class DoneAfterPostLLM:
        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            # Simulate an async POST 201 arriving during the case
            ex._api_calls.append({"method": "POST", "host": "alvo", "path": "/api/v1/routes", "status": 201})
            return {"type": "done", "verdict": "PASS", "reasoning": "Rota criada"}

    ex.page = FakePage()
    case = TestCase(id="TC-ROTA", title="Criar rota", expected="Rota criada")
    _, _, _, final = asyncio.run(ex.run_agent_case(case, DoneAfterPostLLM(), max_steps=3))
    assert final is not None
    assert final["verdict"] == "PASS"


def test_agent_breaks_on_repeated_click_and_oscillating_fill_loops(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakeLocator:
        @property
        def first(self):
            return self

        async def scroll_into_view_if_needed(self, timeout=5000):
            return None

        async def click(self, timeout=10000):
            return None

        async def evaluate(self, script):
            return "input" if "tagName" in script else "text"

        async def fill(self, value, timeout=10000):
            return None

    class FakePage:
        url = "https://alvo.exemplo.com/academico/anos-lectivos"

        def locator(self, sel):
            return FakeLocator()

        async def wait_for_timeout(self, ms):
            return None

        async def wait_for_load_state(self, state, timeout=3000):
            return None

        async def evaluate(self, script):
            return {"url": self.url, "title": "Anos", "hasModal": False, "heads": [], "alerts": [], "main": "X" * 80, "elements": []}

        async def title(self):
            return "Anos"

        async def inner_text(self, sel):
            return "X" * 80

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class ClickLoopLLM:
        def __init__(self) -> None:
            self.calls = 0

        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            self.calls += 1
            return {"type": "click", "ref": "e36"}

    ex.page = FakePage()
    llm1 = ClickLoopLLM()
    case = TestCase(id="TC-LOOP", title="Ano lectivo", expected="Criar ano")
    outcomes, _, _, final = asyncio.run(ex.run_agent_case(case, llm1, max_steps=15))
    assert llm1.calls == 3
    assert final is not None
    assert final["verdict"] == "PARTIAL"
    assert any(o.step_type == "loop_guard" for o in outcomes)

    class OscillatingFillLLM:
        def __init__(self) -> None:
            self.calls = 0

        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            self.calls += 1
            val = "000000000LA041" if self.calls % 2 else "008F181234LA041"
            return {"type": "fill", "ref": "e34", "value": val}

    llm2 = OscillatingFillLLM()
    outcomes2, _, _, final2 = asyncio.run(ex.run_agent_case(case, llm2, max_steps=15))
    assert llm2.calls == 4
    assert final2 is not None
    assert final2["verdict"] == "PARTIAL"
    assert any(o.step_type == "loop_guard" for o in outcomes2)


def test_agent_does_not_false_pass_on_429_interruption_without_assertion(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakePage:
        url = "https://alvo.exemplo.com/responsaveis/novo"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Encarregados", "hasModal": False, "heads": [], "alerts": [], "main": "X" * 80, "elements": []}

        async def title(self):
            return "Encarregados"

        async def inner_text(self, sel):
            return "X" * 80

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class RateLimitedLLM:
        last_error = "HTTP 429"

        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            ex._api_calls.append({"method": "POST", "host": "alvo", "path": "/api/v1/guardians", "status": 200})
            return None

    ex.page = FakePage()
    case = TestCase(id="TC-429", title="Registar encarregado", mutates_data=True, expected="Criar encarregado")
    _, _, _, final = asyncio.run(ex.run_agent_case(case, RateLimitedLLM(), max_steps=5))
    assert final is not None
    assert final["verdict"] == "UNVERIFIABLE"
    assert "HTTP 429" in final["reasoning"]


def test_tel_input_sanitizes_letters_to_valid_digits(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")
    filled: list[str] = []

    class FakeLocator:
        @property
        def first(self):
            return self

        async def scroll_into_view_if_needed(self, timeout=5000):
            return None

        async def evaluate(self, script):
            return "input" if "tagName" in script else "tel"

        async def fill(self, value, timeout=10000):
            filled.append(value)

    class FakePage:
        def locator(self, sel):
            return FakeLocator()

    ex.page = FakePage()
    ok, _ = asyncio.run(ex._perform_agent_action({"type": "fill", "ref": "e8", "value": "92300071CD"}))
    assert ok
    assert len(filled) == 1
    assert filled[0].isdigit()
    assert len(filled[0]) == 9
    assert filled[0].startswith("923")






def test_agent_handles_time_picker_and_spa_edit_navigation(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    html = """<!doctype html>
<html><head><meta charset="utf-8"><title>Formulário</title></head>
<body><main>
  <button id="edit-guardian" title="Editar encarregado" onclick="setTimeout(() => location.href = '/responsaveis/editar/3', 250)">Editar encarregado</button>
  <cgm-time-picker class="cgm-time-picker">
    <label>Hora de recolha <input type="text" placeholder="HH:mm" id="pickup" /></label>
    <button type="button" class="time-icon-button" title="Seleccionar horário" aria-label="Seleccionar horário" aria-expanded="false">🕑</button>
  </cgm-time-picker>
  <cgm-time-picker class="cgm-time-picker">
    <label>Hora de entrega <input type="text" placeholder="HH:mm" id="dropoff" /></label>
    <button type="button" class="time-icon-button" title="Seleccionar horário" aria-label="Seleccionar horário" aria-expanded="false">🕑</button>
  </cgm-time-picker>
</main></body></html>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/responsaveis/editar/"):
                body = "<html><body><main><h1>Editar encarregado</h1></main></body></html>".encode()
            else:
                body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        async def flow():
            cfg = SystemConfig(base_url=f"http://127.0.0.1:{port}")
            async with Executor(cfg, tmp_path, "", "", allow_private=True) as ex:
                await ex.page.goto(cfg.base_url, wait_until="domcontentloaded")
                snap = await ex.snapshot()
                refs = {e["label"]: e["ref"] for e in snap["elements"]}
                inputs = [e["ref"] for e in snap["elements"] if e.get("placeholder") == "HH:mm"]
                buttons = [
                    e["ref"]
                    for e in snap["elements"]
                    if "botão do seletor de horário" in (e.get("hint") or "")
                ]
                assert len(inputs) == 2 and len(buttons) == 2

                # fill_form targeting time-icon-button refs fills both HH:mm inputs in order
                ok, detail = await ex._perform_agent_action(
                    {
                        "type": "fill_form",
                        "fields": [
                            {"ref": buttons[0], "value": "07:30"},
                            {"ref": buttons[1], "value": "14:30"},
                        ],
                    }
                )
                assert ok
                assert "07:30" in detail and "14:30" in detail
                assert await ex.page.locator("#pickup").input_value() == "07:30"
                assert await ex.page.locator("#dropoff").input_value() == "14:30"

                # click on the time field itself is blocked (must use fill)
                ok_click, detail_click = await ex._perform_agent_action(
                    {"type": "click", "ref": inputs[0]}
                )
                assert not ok_click and "usa fill" in detail_click

                # click on time-icon-button with empty input fills a default HH:mm
                await ex.page.locator("#pickup").fill("")
                ok_btn, detail_btn = await ex._perform_agent_action(
                    {"type": "click", "ref": buttons[0]}
                )
                assert ok_btn and "campo HH:mm" in detail_btn
                assert await ex.page.locator("#pickup").input_value() == "08:00"

                # edit button waits for SPA navigation and reports the new URL
                ok_edit, detail_edit = await ex._perform_agent_action(
                    {"type": "click", "ref": refs["Editar encarregado"]}
                )
                assert ok_edit and "/responsaveis/editar/3" in detail_edit
                assert ex.page.url.endswith("/responsaveis/editar/3")

        asyncio.run(flow())
    finally:
        server.shutdown()
        server.server_close()


def test_snapshot_clears_stale_data_gk_refs():
    assert "removeAttribute('data-gk')" in Executor._SNAPSHOT_SCRIPT


def test_select_option_falls_back_to_partial_match(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakeLocator:
        def __init__(self):
            self.chosen = None

        async def select_option(self, label=None, value=None, timeout=8000):
            wanted = str(label or value)
            if wanted not in ("PAI", "FATHER"):
                raise ValueError("option not found")
            self.chosen = wanted

        async def evaluate(self, script):
            return [
                {"value": "", "label": "Seleccionar"},
                {"value": "FATHER", "label": "Pai"},
                {"value": "MOTHER", "label": "Mãe"},
            ]

    loc = FakeLocator()
    chosen = asyncio.run(ex._select_option(loc, "Pai"))
    assert chosen == "Pai" or chosen == "FATHER"
    assert loc.chosen == "FATHER"

def test_agent_pass_after_transient_route_error_then_201(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakePage:
        url = "https://alvo.exemplo.com/responsaveis/novo"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Novo", "hasModal": False, "heads": [], "alerts": [], "main": "GKTEST 1234", "elements": []}

        async def title(self):
            return "Novo"

        async def inner_text(self, sel):
            return "GKTEST 1234"

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class RetryThenSuccessLLM:
        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            ex._api_calls.append({
                "method": "POST", "host": "alvo", "path": "/api/v1/family-registrations",
                "status": 400, "error": "A rota não está disponível para novos contratos",
            })
            ex._api_calls.append({
                "method": "POST", "host": "alvo", "path": "/api/v1/family-registrations",
                "status": 201,
            })
            return {"type": "done", "verdict": "PASS", "reasoning": "Registo criado após trocar de rota"}

    ex.page = FakePage()
    case = TestCase(id="TC-ROTA-RETRY", title="Registar encarregado", mutates_data=True, expected="Registo criado")
    _, _, _, final = asyncio.run(ex.run_agent_case(case, RetryThenSuccessLLM(), max_steps=3))
    assert final is not None
    assert final["verdict"] == "PASS"


def test_agent_downgrades_pass_when_last_mutation_failed(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "", "")

    class FakePage:
        url = "https://alvo.exemplo.com/responsaveis/novo"

        async def evaluate(self, script):
            return {"url": self.url, "title": "Novo", "hasModal": False, "heads": [], "alerts": [], "main": "erro", "elements": []}

        async def title(self):
            return "Novo"

        async def inner_text(self, sel):
            return "erro"

        async def screenshot(self, path, full_page=True):
            from pathlib import Path

            Path(path).write_bytes(b"png")

    class FailedLastMutationLLM:
        def available(self) -> bool:
            return True

        async def plan_agent_action(self, *args, **kwargs):
            ex._api_calls.append({"method": "POST", "host": "alvo", "path": "/api/v1/family-registrations", "status": 201})
            ex._api_calls.append({"method": "POST", "host": "alvo", "path": "/api/v1/family-registrations", "status": 400})
            return {"type": "done", "verdict": "PASS", "reasoning": "Registo criado"}

    ex.page = FakePage()
    case = TestCase(id="TC-ROTA-FAIL", title="Registar encarregado", mutates_data=True, expected="Registo criado")
    _, _, _, final = asyncio.run(ex.run_agent_case(case, FailedLastMutationLLM(), max_steps=3))
    assert final is not None
    assert final["verdict"] == "UNVERIFIABLE"
