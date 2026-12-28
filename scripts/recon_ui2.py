from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://app.cgmapro.co.ao"
OUT = Path(__file__).resolve().parents[1] / "runs" / "_inspect" / "ui2"
OUT.mkdir(parents=True, exist_ok=True)

ROUTES = [
    "dashboard",
    "responsaveis/lista",
    "academico/anos-lectivos",
    "academico/classes",
    "academico/matriculas",
    "contratos/lista",
    "motoristas/lista",
    "financeiro/pagamentos",
    "veiculos/lista",
]


def slug(route: str) -> str:
    return route.replace("/", "_")


def main() -> None:
    user, password = sys.argv[1], sys.argv[2]
    out: dict[str, object] = {"routes": []}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()

        api_calls: list[dict[str, object]] = []
        console: list[str] = []
        page.on(
            "response",
            lambda r: api_calls.append(
                {"m": r.request.method, "u": r.url.split(BASE)[-1], "s": r.status}
            )
            if "/api/v1/" in r.url
            else None,
        )
        page.on(
            "console",
            lambda m: console.append(f"{m.type}: {m.text[:160]}")
            if m.type in ("error", "warning")
            else None,
        )

        page.goto(f"{BASE}/login", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("input[name=username]", timeout=30000)
        page.fill("input[name=username]", user)
        page.fill("input[name=password]", password)
        page.click("button[type=submit]")
        page.wait_for_url("**/dashboard**", timeout=40000)

        for route in ROUTES:
            api_calls.clear()
            console.clear()
            entry: dict[str, object] = {"route": route}
            import time as _t

            t0 = _t.time()
            try:
                page.goto(f"{BASE}/{route}", wait_until="commit", timeout=90000)
                page.wait_for_load_state("domcontentloaded", timeout=90000)
            except Exception as exc:
                entry["nav_err"] = type(exc).__name__
            try:
                page.wait_for_load_state("networkidle", timeout=25000)
            except Exception:
                pass
            entry["load_s"] = round(_t.time() - t0, 1)
            # wait for app content to settle (up to ~18s)
            for _ in range(9):
                page.wait_for_timeout(2000)
                txt = page.evaluate("() => (document.body.innerText||'').trim().length")
                if txt and txt > 100:
                    break
            page.wait_for_timeout(1000)
            # extra grace for blank pages
            txt = page.evaluate("() => (document.body.innerText||'').trim().length")
            if txt < 200:
                page.wait_for_timeout(4000)
            body = page.evaluate("() => (document.body.innerText||'').trim()")
            entry["final_url"] = page.url
            entry["body_len"] = len(body)
            entry["api"] = sorted(
                {(c["m"], c["u"], c["s"]) for c in api_calls}, key=lambda t: str(t)
            )
            entry["console"] = list(console)[:10]
            low = body.lower()
            entry["em_breve"] = "em breve" in low
            entry["empty_markers"] = [
                m for m in ["nenhum", "sem dados", "sem registos", "não existem", "vazio"]
                if m in low
            ]
            entry["snippet"] = " ".join(body.split())[:260]
            shot = OUT / f"{slug(route)}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                pass
            out["routes"].append(entry)
            print(f"{route:30} body={len(body):4} api={len(entry['api']):2} "
                  f"console={len(entry['console']):2} em_breve={entry['em_breve']}")

        ctx.close()
        browser.close()

    (OUT / "recon2.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT / "recon2.json")


if __name__ == "__main__":
    main()
