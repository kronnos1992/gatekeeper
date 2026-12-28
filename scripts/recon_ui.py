from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://app.cgmapro.co.ao"
OUT = Path(__file__).resolve().parents[1] / "runs" / "_inspect" / "ui"
OUT.mkdir(parents=True, exist_ok=True)

ROUTES = [
    "dashboard",
    "responsaveis/lista",
    "dependentes/lista",
    "academico/anos-lectivos",
    "academico/classes",
    "academico/matriculas",
    "academico/politicas",
    "contratos/lista",
    "contratos/ciclo-vida",
    "financeiro/obrigacoes",
    "financeiro/cobrancas",
    "financeiro/pagamentos",
    "financeiro/transaccoes",
    "financeiro/historico",
    "financeiro/metodos",
    "financeiro/operacoes",
    "faturas",
    "rotas/lista",
    "veiculos/lista",
    "motoristas/lista",
    "monitores/lista",
    "administracao/utilizadores",
    "administracao/perfis",
    "administracao/permissoes",
    "configuracoes/contratos",
    "configuracoes/multa",
]


def slug(route: str) -> str:
    return route.replace("/", "_")


def main() -> None:
    user = sys.argv[1]
    password = sys.argv[2]
    report: dict[str, object] = {"base": BASE, "login": {}, "menu": [], "routes": []}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        page.goto(f"{BASE}/login", wait_until="networkidle", timeout=45000)
        page.screenshot(path=str(OUT / "00_login.png"), full_page=True)
        inputs = page.eval_on_selector_all(
            "input",
            "els => els.map(e => ({name:e.name,type:e.type,id:e.id,placeholder:e.placeholder,"
            "'aria':e.getAttribute('aria-label')}))",
        )
        buttons = page.eval_on_selector_all(
            "button",
            "els => els.map(e => ({type:e.type,text:(e.innerText||'').trim().slice(0,60)}))",
        )
        report["login"] = {"url": page.url, "inputs": inputs, "buttons": buttons}

        login_errors = list(errors)

        page.fill("input[name=username]", user)
        page.fill("input[name=password]", password)
        page.click("button[type=submit]")
        try:
            page.wait_for_url("**/dashboard**", timeout=30000)
        except Exception:
            page.wait_for_timeout(3000)
        page.wait_for_load_state("networkidle", timeout=15000)
        page.screenshot(path=str(OUT / "01_after_login.png"), full_page=True)
        report["login"]["final_url"] = page.url
        report["login"]["errors"] = login_errors

        try:
            nav = page.eval_on_selector_all(
                "nav a, aside a, [role=navigation] a",
                "els => els.map(e => (e.innerText||'').trim()).filter(Boolean)",
            )
            report["menu"] = sorted(set(nav))
        except Exception as exc:
            report["menu"] = [f"err {exc}"]

        for route in ROUTES:
            errors.clear()
            url = f"{BASE}/{route}"
            entry: dict[str, object] = {"route": route}
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            page.wait_for_timeout(700)
            shot = OUT / f"{slug(route)}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                pass
            entry["final_url"] = page.url
            entry["title"] = page.title()
            entry["redirected_login"] = "/login" in page.url
            entry["errors"] = list(errors)
            try:
                body = page.inner_text("body")
            except Exception:
                body = ""
            entry["body_len"] = len(body)
            entry["snippet"] = " ".join(body.split())[:280]
            try:
                h = page.eval_on_selector_all(
                    "h1,h2,h3",
                    "els => els.map(e => (e.innerText||'').trim()).filter(Boolean).slice(0,8)",
                )
                entry["headings"] = h
            except Exception:
                entry["headings"] = []
            report["routes"].append(entry)

        ctx.close()
        browser.close()

    (OUT / "recon.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT / "recon.json")
    print("menu", len(report["menu"]), "routes", len(report["routes"]))
    print("login_final", report["login"].get("final_url"))


if __name__ == "__main__":
    main()
