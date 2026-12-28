import asyncio
import os
import sys

from playwright.async_api import async_playwright

BASE = os.environ.get("GATEKEEPER_BASE", "http://127.0.0.1:8010")
TARGET = os.environ.get("GATEKEEPER_TARGET", "")
USER = os.environ.get("GATEKEEPER_USER", "")
PASSWORD = os.environ.get("GATEKEEPER_PASSWORD", "")


async def main(requirements: str, activities: str, status_filter: str = "Em validação") -> int:
    if not TARGET or not USER or not PASSWORD:
        print("ERRO: defina GATEKEEPER_TARGET, GATEKEEPER_USER e GATEKEEPER_PASSWORD no ambiente.")
        return 2
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        run_id = {"value": ""}

        async def on_response(resp):
            if resp.request.method == "POST" and resp.url.endswith("/api/runs"):
                try:
                    data = await resp.json()
                    run_id["value"] = data.get("id") or data.get("run_id") or ""
                except Exception:
                    pass

        page.on("response", lambda r: asyncio.create_task(on_response(r)))

        await page.goto(BASE + "/", wait_until="networkidle")
        files = page.locator("input[type=file]")
        await files.nth(0).set_input_files(requirements)
        await files.nth(1).set_input_files(activities)
        await page.locator("input[type=url]").fill(TARGET)
        await page.get_by_label("Utilizador").fill(USER)
        await page.get_by_label("Palavra-passe").fill(PASSWORD)
        await page.get_by_label("Estado dos itens a validar").fill(status_filter)
        await page.get_by_role("button", name="Iniciar").click()

        for _ in range(60):
            if run_id["value"]:
                break
            await page.wait_for_timeout(500)
        if not run_id["value"]:
            print("ERRO: run id nao capturado")
            await browser.close()
            return 1
        rid = run_id["value"]
        print(f"RUN {rid} iniciado via UI")

        last = ""
        for _ in range(700):
            try:
                resp = await page.request.get(f"{BASE}/api/runs/{rid}")
                state = await resp.json()
            except Exception as exc:
                print("poll erro", exc)
                await page.wait_for_timeout(2000)
                continue
            status = state.get("status")
            status_l = (status or "").lower()
            message = state.get("message", "")
            progress = state.get("progress", 0)
            line = f"[{progress:>3}%] {status} {message}"
            if line != last:
                print(line)
                last = line
            if status_l in ("done", "failed"):
                report = state.get("report") or {}
                print("DECISAO:", report.get("decision"))
                print("RESUMO:", (report.get("summary") or "")[:400])
                if state.get("error"):
                    print("ERRO:", state["error"])
                await browser.close()
                return 0 if status_l == "done" else 1
            await page.wait_for_timeout(2000)

        print("TIMEOUT a aguardar conclusao")
        await browser.close()
        return 1


if __name__ == "__main__":
    req = sys.argv[1] if len(sys.argv) > 1 else "runs/8160cd0e9d29/requirements.pdf"
    act = sys.argv[2] if len(sys.argv) > 2 else "runs/8160cd0e9d29/activities.pdf"
    status = sys.argv[3] if len(sys.argv) > 3 else "Em validação"
    raise SystemExit(asyncio.run(main(req, act, status)))
