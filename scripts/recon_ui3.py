from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://app.cgmapro.co.ao"
OUT = Path(__file__).resolve().parents[1] / "runs" / "_inspect" / "ui3"
OUT.mkdir(parents=True, exist_ok=True)

ROUTES = [
    "dependentes/lista",
    "academico/politicas",
    "contratos/ciclo-vida",
    "financeiro/obrigacoes",
    "financeiro/cobrancas",
    "financeiro/transaccoes",
    "financeiro/historico",
    "financeiro/metodos",
    "financeiro/operacoes",
    "rotas/lista",
    "monitores/lista",
    "administracao/perfis",
    "administracao/permissoes",
    "configuracoes/contratos",
    "configuracoes/multa",
    "faturas",
]


def slug(route: str) -> str:
    return route.replace("/", "_")


SCRIPT = """() => {
  const nav = document.querySelector('nav, aside');
  const navText = nav ? (nav.innerText||'') : '';
  const body = document.body.innerText || '';
  let main = body;
  if (navText) main = body.split(navText).join('');
  const h = Array.from(document.querySelectorAll('h1,h2,h3,header'))
    .map(e => (e.innerText||'').trim()).filter(Boolean).slice(0,12);
  return {body, navText, main, headings: h};
}"""


def main() -> None:
    user, password = sys.argv[1], sys.argv[2]
    out: dict[str, object] = {"routes": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        api: list[dict[str, object]] = []
        page.on(
            "response",
            lambda r: api.append({"m": r.request.method, "u": r.url.split(BASE)[-1], "s": r.status})
            if "/api/v1/" in r.url
            else None,
        )
        page.goto(f"{BASE}/login", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector("input[name=username]", timeout=40000)
        page.fill("input[name=username]", user)
        page.fill("input[name=password]", password)
        page.click("button[type=submit]")
        page.wait_for_url("**/dashboard**", timeout=45000)
        for route in ROUTES:
            api.clear()
            entry: dict[str, object] = {"route": route}
            t0 = time.time()
            try:
                page.goto(f"{BASE}/{route}", wait_until="commit", timeout=90000)
                page.wait_for_load_state("domcontentloaded", timeout=90000)
            except Exception as exc:
                entry["nav_err"] = type(exc).__name__
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            for _ in range(8):
                page.wait_for_timeout(1800)
                txt = page.evaluate("() => (document.body.innerText||'').trim().length")
                if txt and txt > 100:
                    break
            page.wait_for_timeout(800)
            entry["load_s"] = round(time.time() - t0, 1)
            try:
                info = page.evaluate(SCRIPT)
            except Exception:
                info = {"body": "", "navText": "", "main": "", "headings": []}
            main_txt = " ".join((info.get("main") or "").split())
            low = main_txt.lower()
            entry["final_url"] = page.url
            entry["main_len"] = len(main_txt)
            entry["api"] = sorted({(c["m"], c["u"], c["s"]) for c in api}, key=lambda t: str(t))
            entry["headings"] = info.get("headings", [])
            entry["em_breve_main"] = "em breve" in low
            entry["empty_markers"] = [
                m for m in ["nenhum", "sem dados", "sem registos", "não existem", "vazio", "sem resultados"]
                if m in low
            ]
            entry["main_snippet"] = main_txt[:400]
            try:
                page.screenshot(path=str(OUT / f"{slug(route)}.png"), full_page=True)
            except Exception:
                pass
            out["routes"].append(entry)
            print(f"{route:28} main={len(main_txt):4} api={len(entry['api']):2} "
                  f"em_breve={entry['em_breve_main']} t={entry['load_s']}s")
        ctx.close()
        browser.close()
    (OUT / "recon3.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT / "recon3.json")


if __name__ == "__main__":
    main()
