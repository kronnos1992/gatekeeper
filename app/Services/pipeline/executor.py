from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.Models.config import (
    SystemConfig,
    allowed_origins,
    url_origin,
    validate_target_url,
)
from app.Models.domain import Evidence, ExtraCheck, Step, StepOutcome, StepType, TestCase, Verdict


class Executor:
    def __init__(
        self,
        config: SystemConfig,
        run_dir: Path,
        username: str,
        password: str,
        totp: str = "",
        allow_private: bool = False,
        cancel_check: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.run_dir = run_dir
        self.username = username
        self.password = password
        self.totp = totp
        self.allow_private = allow_private
        self._cancel_check = cancel_check
        self._allowed_origins = allowed_origins(config)
        self._checked_hosts: dict[str, bool] = {}
        self._pw = None
        self._browser = None
        self._context = None
        self.page = None
        self._http: httpx.AsyncClient | None = None
        self._last_json = None
        self._api_calls: list[dict[str, object]] = []
        self._token = ""

    def _on_response(self, response: object) -> None:
        try:
            url = response.url  # type: ignore[attr-defined]
            parsed = urlsplit(url)
            markers = self.config.api_path_markers or ["/api/", "/graphql"]
            host = (parsed.hostname or "").lower()
            is_api = any(marker in parsed.path for marker in markers) or host.startswith("api.")
            if not is_api:
                return
            path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            entry: dict[str, object] = {
                "method": response.request.method,  # type: ignore[attr-defined]
                "host": parsed.netloc,
                "path": path,
                "status": response.status,  # type: ignore[attr-defined]
            }
            self._api_calls.append(entry)
            if int(entry["status"]) >= 400 and hasattr(response, "text"):
                async def _capture_err(resp: object = response, target: dict[str, object] = entry) -> None:
                    try:
                        txt = await resp.text()  # type: ignore[attr-defined]
                        if txt:
                            target["error"] = " ".join(txt.split())[:220]
                    except Exception:
                        pass

                try:
                    asyncio.get_running_loop().create_task(_capture_err())
                except RuntimeError:
                    pass
        except Exception:
            pass

    async def __aenter__(self) -> "Executor":
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=True)
        except Exception as exc:
            await self._pw.stop()
            self._pw = None
            raise RuntimeError(
                "Não foi possível iniciar o Chromium do Playwright. "
                "Execute 'playwright install chromium' e tente novamente."
            ) from exc
        self._context = await self._browser.new_context()
        if not self.allow_private:
            await self._context.route("**/*", self._route_guard)
        self.page = await self._context.new_page()
        self.page.on("response", self._on_response)
        self._http = httpx.AsyncClient(timeout=30.0, follow_redirects=False)
        return self

    async def _route_guard(self, route: object) -> None:
        url = str(route.request.url)  # type: ignore[attr-defined]
        parts = urlsplit(url)
        if parts.scheme in ("data", "blob", "about"):
            await route.continue_()  # type: ignore[attr-defined]
            return
        host = (parts.hostname or "").lower()
        cache_key = f"{parts.scheme}://{host}:{parts.port or ''}"
        allowed = self._checked_hosts.get(cache_key)
        if allowed is None:
            try:
                await asyncio.to_thread(validate_target_url, url, self.allow_private)
                allowed = True
            except ValueError:
                allowed = False
            self._checked_hosts[cache_key] = allowed
        if not allowed:
            await route.abort("blockedbyclient")  # type: ignore[attr-defined]
            return
        await route.continue_()  # type: ignore[attr-defined]

    async def __aexit__(self, *exc: object) -> None:
        if self._http is not None:
            await self._http.aclose()
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()

    def _validate_url(self, resolved: str) -> str:
        if not resolved:
            return resolved
        return validate_target_url(resolved, allow_private=self.allow_private)

    def _url(self, target: str) -> str:
        cleaned = (target or "").strip()
        if cleaned.startswith(("http://", "https://")) or "://" in cleaned:
            return self._validate_url(cleaned)
        base = (self.config.base_url or "").rstrip("/")
        resolved = f"{base}/{cleaned.lstrip('/')}" if cleaned else base
        return self._validate_url(resolved)

    def _api_url(self, target: str) -> str:
        cleaned = (target or "").strip()
        if cleaned.startswith(("http://", "https://")) or "://" in cleaned:
            return self._validate_url(cleaned)
        base = (self.config.api_base or self.config.base_url or "").rstrip("/")
        if cleaned and base:
            base_parts = urlsplit(base)
            base_path = base_parts.path.rstrip("/")
            norm_target = "/" + cleaned.lstrip("/")
            if base_path and (norm_target == base_path or norm_target.startswith(base_path + "/")):
                resolved = f"{base_parts.scheme}://{base_parts.netloc}{norm_target}"
                return self._validate_url(resolved)
        resolved = f"{base}/{cleaned.lstrip('/')}" if cleaned else base
        return self._validate_url(resolved)

    def _auth_headers_for(self, url: str) -> dict[str, str]:
        if not self._token:
            return {}
        if self._allowed_origins and url_origin(url) not in self._allowed_origins:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    async def _sync_cookies(self) -> None:
        if self._context is None or self._http is None:
            return
        cookies = await self._context.cookies()
        for cookie in cookies:
            domain = cookie.get("domain") or ""
            path = cookie.get("path") or "/"
            self._http.cookies.set(cookie["name"], cookie["value"], domain=domain, path=path)

    async def _idle(self, timeout: int = 8000) -> None:
        if self.page is None:
            return
        try:
            await self.page.wait_for_load_state("networkidle", timeout=timeout)
        except Exception:
            pass

    async def login(self) -> None:
        auth = self.config.auth
        if not auth.login_url:
            if self.config.base_url:
                await self.page.goto(self.config.base_url, wait_until="domcontentloaded", timeout=60000)
                await self._idle()
            return
        await self.page.goto(auth.login_url, wait_until="domcontentloaded", timeout=60000)
        if auth.username_field:
            await self.page.fill(auth.username_field, self.username)
        if auth.password_field:
            await self.page.fill(auth.password_field, self.password)
        if auth.totp_field and self.totp:
            await self.page.fill(auth.totp_field, self.totp)
        if auth.submit_selector:
            await self.page.click(auth.submit_selector)
        await self._idle()
        authenticated = await self._await_authenticated()
        await self._sync_cookies()
        await self._capture_token()
        if not authenticated and not self._token:
            if auth.success_selector:
                try:
                    await self.page.wait_for_selector(auth.success_selector, timeout=10000)
                    authenticated = True
                except Exception:
                    pass
        if not authenticated and not self._token:
            raise RuntimeError(
                "Autenticação não concluída (timeout). Verifique credenciais, URL e "
                "disponibilidade do sistema e tente novamente."
            )

    async def _await_authenticated(self, timeout_ms: int = 45000) -> bool:
        if self.page is None:
            return False
        auth = self.config.auth
        selector = auth.authenticated_selector or auth.success_selector
        keys = auth.token_keys or []
        expected_path = urlsplit(auth.post_login_url).path if auth.post_login_url else ""
        if not selector and not keys and not expected_path:
            return False
        clauses: list[str] = []
        if selector:
            clauses.append(f"!!document.querySelector({json.dumps(selector)})")
        if keys:
            keys_json = json.dumps(keys)
            clauses.append(
                f"{keys_json}.some(k => !!(window.localStorage.getItem(k) || window.sessionStorage.getItem(k)))"
            )
        if expected_path:
            clauses.append(f"window.location.pathname.indexOf({json.dumps(expected_path)}) >= 0")
        condition = " || ".join(clauses)
        try:
            await self.page.wait_for_function(f"() => {condition}", timeout=timeout_ms)
            return True
        except Exception:
            return False

    async def _capture_token(self) -> None:
        if self.page is None:
            return
        auth = self.config.auth
        fields = auth.token_json_fields or ["token", "accessToken"]
        for key in auth.token_keys or []:
            try:
                raw = await self.page.evaluate(
                    "k => window.localStorage.getItem(k) || window.sessionStorage.getItem(k)",
                    key,
                )
            except Exception:
                continue
            if not raw:
                continue
            token = None
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    for field in fields:
                        token = data.get(field)
                        if token:
                            break
                    if not token and isinstance(data.get("data"), dict):
                        for field in fields:
                            token = data["data"].get(field)
                            if token:
                                break
                elif isinstance(data, str):
                    token = data
            except Exception:
                cleaned = raw.strip()
                token = cleaned if len(cleaned) >= 12 and " " not in cleaned else None
            if token:
                self._token = str(token)
                return

    _MAIN_SCRIPT = """() => {
      const nav = document.querySelector('nav, aside');
      const navText = nav ? (nav.innerText||'') : '';
      const body = document.body.innerText || '';
      let main = body;
      if (navText) main = body.split(navText).join('');
      const heads = Array.from(document.querySelectorAll('h1,h2,h3'))
        .map(e => (e.innerText||'').trim()).filter(Boolean).slice(0,10);
      return {body, navText, main, heads};
    }"""

    _SNAPSHOT_SCRIPT = r"""() => {
      document.querySelectorAll('[data-gk]').forEach(el => el.removeAttribute('data-gk'));
      const norm = (s) => (s||'').replace(/\s+/g,' ').trim().slice(0,120);
      const clone = document.body.cloneNode(true);
      clone.querySelectorAll('nav, aside, script, style, noscript').forEach(e => e.remove());
      clone.querySelectorAll('select').forEach(sel => {
        const opt = sel.options && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
        const span = document.createElement('span');
        span.textContent = opt ? (' [' + opt.text + '] ') : '';
        sel.replaceWith(span);
      });
      const main = (clone.innerText || '').replace(/\s+/g,' ').trim();
      const heads = Array.from(document.querySelectorAll('h1,h2,h3'))
        .map(e => (e.innerText||'').trim()).filter(Boolean).slice(0,10);
      const vis = (el) => {
        const r = el.getBoundingClientRect();
        const st = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
      };
      const labelFor = (el) => {
        const tag = el.tagName.toLowerCase();
        if (tag === 'button' || tag === 'a' || el.getAttribute('role') === 'button' || el.getAttribute('role') === 'link' || el.getAttribute('role') === 'tab' || el.getAttribute('role') === 'menuitem') {
          return norm(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '');
        }
        let t = '';
        if (el.labels && el.labels[0]) {
          const lblClone = el.labels[0].cloneNode(true);
          lblClone.querySelectorAll('select, option').forEach(x => x.remove());
          t = lblClone.innerText || '';
        }
        if (!t && el.id) {
          const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
          if (lbl) t = lbl.innerText || '';
        }
        if (!t) {
          const parentLbl = el.closest('label');
          if (parentLbl) t = parentLbl.innerText || '';
        }
        if (!t) {
          const box = el.closest('.form-group, .field, .cgm-field, .cgm-form-group');
          const lbl = box ? box.querySelector('label') : null;
          if (lbl && !lbl.contains(el)) t = lbl.innerText || '';
        }
        if (!t) t = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || el.getAttribute('title') || '';
        return norm(t);
      };
      const roleOf = (el) => {
        const tag = el.tagName.toLowerCase();
        if (el.getAttribute('role')) return el.getAttribute('role');
        if (tag === 'a' && el.getAttribute('href')) return 'link';
        if (tag === 'button' || (tag === 'input' && ['button','submit','reset'].includes((el.type||'').toLowerCase()))) return 'button';
        if (tag === 'select') return 'select';
        if (tag === 'textarea' || (tag === 'input' && !['hidden','checkbox','radio','button','submit','reset'].includes((el.type||'').toLowerCase()))) return 'textbox';
        if (tag === 'input' && (el.type||'').toLowerCase() === 'checkbox') return 'checkbox';
        if (tag === 'input' && (el.type||'').toLowerCase() === 'radio') return 'radio';
        if (el.isContentEditable) return 'textbox';
        return tag;
      };
      const modalSel = '[role="dialog"], dialog[open], [aria-modal="true"], .modal.show, .modal[style*="display: block"], [class*="modal-dialog"], [class*="modal-content"], [class*="modal-card"], [class*="cgm-modal"], [class*="drawer"], [class*="sheet"], [class*="overlay"]';
      const modals = Array.from(document.querySelectorAll(modalSel)).filter(el => {
        if (!vis(el) || !el.querySelector('input,select,textarea,button')) return false;
        const r = el.getBoundingClientRect();
        return r.width > 120 && r.height > 80;
      });
      const inAnyModal = (el) => modals.some(m => m.contains(el));
      const inNav = (el) => !!el.closest('nav, aside');
      const selector = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=menuitem],[role=tab],[role=combobox],[role=option],[contenteditable="true"]';
      const allNodes = Array.from(document.querySelectorAll(selector)).filter(vis);
      document.querySelectorAll('[data-gk]').forEach(el => el.removeAttribute('data-gk'));
      const modalNodes = allNodes.filter(inAnyModal);
      const mainNodes = allNodes.filter(el => !inAnyModal(el) && !inNav(el));
      const navNodes = allNodes.filter(el => !inAnyModal(el) && inNav(el));
      const ordered = modalNodes.length > 0 ? modalNodes : [...mainNodes, ...navNodes];
      const elements = [];
      let i = 0;
      for (const el of ordered) {
        const role = roleOf(el);
        const label = labelFor(el);
        if (!label && !['textbox','select','checkbox','radio'].includes(role)) continue;
        const ref = 'e' + (++i);
        el.setAttribute('data-gk', ref);
        const item = {ref, role, label};
        if (inAnyModal(el)) item.inModal = true;
        const expanded = el.getAttribute('aria-expanded');
        if (expanded !== null) item.expanded = expanded === 'true';
        const tag = el.tagName.toLowerCase();
        if (tag === 'button' && /time-icon-button/.test(String(el.className||''))) {
          const box = el.closest('cgm-time-picker, [class*="time-picker"]') || el.parentElement;
          const inp = box && box.querySelector('input[placeholder="HH:mm"]');
          const inpRef = inp ? inp.getAttribute('data-gk') : '';
          item.hint = 'botão do seletor de horário (não é campo de texto); NÃO fazer fill nem clicar repetidamente'
            + (inpRef ? '; usa fill no campo HH:mm ' + inpRef + ' com HH:mm (24h)' : '');
        }
        if (tag === 'input') {
          item.inputType = (el.type||'text').toLowerCase();
          if ((el.getAttribute('placeholder')||'').trim() === 'HH:mm') {
            item.hint = 'campo de horário HH:mm (24h): preencher directamente com fill (ex.: 07:00); não fazer click';
          }
        }
        if (el.placeholder) item.placeholder = norm(el.placeholder);
        if (el.required) item.required = true;
        if (tag === 'a') { const h = el.getAttribute('href')||''; if (h.startsWith('/')) item.href = h; }
        if (el.disabled) item.disabled = true;
        if (el.readOnly) item.readonly = true;
        if (['textbox','select'].includes(role)) {
          const v = (el.value||'');
          if (v) item.value = norm(v);
          let hintText = '';
          const descId = el.getAttribute('aria-describedby');
          if (descId) {
            const d = document.getElementById(descId);
            if (d) hintText = norm(d.innerText || '');
          }
          if (!hintText && el.parentElement) {
            const box = el.closest('.form-group, .field, .cgm-field, .cgm-form-group') || el.parentElement;
            const hintNode = box.querySelector('small, .hint, .help-text, .form-text, [class*="hint"], [class*="helper"], [class*="error"], [class*="invalid"]');
            if (hintNode && !hintNode.contains(el) && vis(hintNode)) {
              hintText = norm(hintNode.innerText || '');
            }
          }
          if (hintText && hintText !== label) item.hint = hintText;
        }
        if (tag === 'select') {
          item.options = Array.from(el.options).slice(0, 15).map(o => ({value: o.value, label: norm(o.text)}));
        }
        elements.push(item);
        if (elements.length >= 100) break;
      }
      const alertNodes = Array.from(document.querySelectorAll('[role="alert"], [role="status"], .toast, .alert, .error, .text-danger, .invalid-feedback, [class*="error"], [class*="invalid"], [aria-invalid="true"]')).filter(vis);
      const alerts = Array.from(new Set(alertNodes.map(e => norm(e.innerText || e.getAttribute('aria-errormessage') || '')).filter(t => t && t.length <= 140))).slice(0, 10);
      return {url: location.href, title: document.title || '', hasModal: modals.length > 0, heads, alerts, main: main.slice(0,3500), elements};
    }"""

    def _slug(self, value: str) -> str:
        text = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
        return text or "root"

    async def _main_info(self) -> dict[str, object]:
        try:
            return await self.page.evaluate(self._MAIN_SCRIPT)
        except Exception:
            return {"body": "", "navText": "", "main": "", "heads": []}

    async def _wait_content(self, max_seconds: float = 6.0) -> None:
        deadline = time.perf_counter() + max(0.5, max_seconds)
        while time.perf_counter() < deadline:
            info = await self._main_info()
            if len(str(info.get("main") or "").strip()) > 50:
                return
            await self.page.wait_for_timeout(250)

    async def _settle(self) -> None:
        await self._wait_content(6.0)
        await self._idle(timeout=3000)

    async def discover_links(self) -> list[dict[str, str]]:
        if self.page is None:
            return []
        try:
            raw = await self.page.eval_on_selector_all(
                "nav a, aside a, [role='navigation'] a, [role='menuitem'][href]",
                "els => els.map(e => ({href: e.getAttribute('href')||'', text:(e.innerText||'').trim()}))",
            )
        except Exception:
            return []
        seen: set[str] = set()
        links: list[dict[str, str]] = []
        base_origin = url_origin(self.config.base_url or getattr(self.page, "url", ""))
        for item in raw:
            href = str(item.get("href") or "").strip()
            label = str(item.get("text") or "").strip()
            if href.startswith(("http://", "https://")):
                if base_origin and url_origin(href) != base_origin:
                    continue
                parsed = urlsplit(href)
                href = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            if not href.startswith("/") or href.startswith("//"):
                continue
            if href in seen or href.startswith(("/login", "/logout", "/register")):
                continue
            seen.add(href)
            links.append({"path": href, "label": label or href})
        return links

    async def crawl(self, max_pages: int = 60, nfr: float = 3.0) -> list[dict[str, object]]:
        links = await self.discover_links()
        findings: list[dict[str, object]] = []
        markers = [m.lower() for m in (self.config.not_implemented_markers or ["em breve"])]
        for link in links[:max_pages]:
            if self._cancel_check is not None:
                self._cancel_check()
            path, label = link["path"], link["label"]
            start = len(self._api_calls)
            t0 = time.perf_counter()
            nav_err = ""
            try:
                await self.page.goto(self._url(path), wait_until="commit", timeout=60000)
                await self.page.wait_for_load_state("domcontentloaded", timeout=60000)
            except Exception as exc:
                nav_err = type(exc).__name__
            await self._wait_content(min(max(nfr + 2.0, 4.0), 8.0))
            load_s = round(time.perf_counter() - t0, 2)
            await self._idle(timeout=2500)
            info = await self._main_info()
            main_text = str(info.get("main") or "").strip()
            calls = self._api_calls[start:]
            data_calls = [c for c in calls if "/auth/" not in str(c.get("path", ""))]
            api_error = any(int(c.get("status", 0)) >= 400 for c in data_calls)
            rendered = len(main_text) >= 60 and not nav_err
            low_text = main_text.lower()
            em_breve = any(marker in low_text for marker in markers)
            shot = ""
            try:
                shot = await self._screenshot(f"crawl_{self._slug(path)}")
            except Exception:
                pass
            findings.append(
                {
                    "path": path,
                    "label": label,
                    "rendered": rendered,
                    "em_breve": em_breve,
                    "api_error": api_error,
                    "api": [f"{c['method']} {c['path']} {c['status']}" for c in data_calls],
                    "load_s": load_s,
                    "nfr_ok": load_s <= nfr,
                    "snippet": " ".join(main_text.split())[:240],
                    "nav_err": nav_err,
                    "evidence": shot,
                }
            )
        return findings

    async def evaluate_check(self, check: ExtraCheck) -> dict[str, object]:
        if check.kind == "manual":
            return {
                "ok": check.verdict == Verdict.PASS,
                "verdict": check.verdict,
                "detail": check.note,
                "evidence": [],
                "status": None,
            }
        if check.kind == "api":
            await self._sync_cookies()
            if self._http is None:
                return {"ok": False, "verdict": check.on_fail, "detail": "sem cliente HTTP", "evidence": [], "status": None}
            url = self._api_url(check.path)
            try:
                response = await self._http.request(
                    check.method.upper(), url, headers=self._auth_headers_for(url)
                )
                status = response.status_code
                detail = f"{check.method.upper()} {url} -> {status}"
            except Exception as exc:
                return {"ok": False, "verdict": check.on_fail, "detail": f"erro: {exc}", "evidence": [], "status": None}
            if status == check.expect_status:
                return {"ok": True, "verdict": Verdict.PASS, "detail": detail, "evidence": [], "status": status}
            verdict = check.on_missing if status == 404 else check.on_fail
            return {"ok": False, "verdict": verdict, "detail": detail, "evidence": [], "status": status}
        try:
            await self.page.goto(self._url(check.path), wait_until="commit", timeout=60000)
            await self.page.wait_for_load_state("domcontentloaded", timeout=60000)
        except Exception:
            pass
        await self._settle()
        info = await self._main_info()
        main_text = str(info.get("main") or "").strip()
        rendered = len(main_text) >= 60
        ok = rendered and (not check.expect_text or check.expect_text in main_text)
        if ok:
            verdict = Verdict.PASS
        elif not rendered:
            verdict = check.on_missing
        else:
            verdict = check.on_fail
        shot = ""
        try:
            shot = await self._screenshot(f"check_{self._slug(check.id)}")
        except Exception:
            pass
        detail = f"{check.path}: " + ("OK" if ok else ("sem conteúdo" if not rendered else "texto esperado ausente"))
        return {"ok": ok, "verdict": verdict, "detail": detail, "evidence": [shot] if shot else [], "status": None}

    async def snapshot(self) -> dict[str, object]:
        if self.page is None:
            return {"url": "", "title": "", "heads": [], "main": "", "elements": []}
        try:
            return await self.page.evaluate(self._SNAPSHOT_SCRIPT)
        except Exception:
            return {"url": getattr(self.page, "url", ""), "title": "", "heads": [], "main": "", "elements": []}

    async def _select_option(self, locator, value: str, timeout: int = 8000) -> str:
        """Seleciona opção por rótulo/valor, com fallback para correspondência parcial."""
        try:
            await locator.select_option(label=value, timeout=timeout)
            return value
        except Exception:
            pass
        try:
            await locator.select_option(value=value, timeout=timeout)
            return value
        except Exception:
            pass
        opts = await locator.evaluate(
            "el => Array.from(el.options || []).map(o => ({value: o.value, label: (o.text || '').trim()}))"
        )
        if not isinstance(opts, list):
            raise ValueError(f"opção '{value}' não encontrada")
        wanted = str(value).strip().lower()
        placeholder = ("seleccionar", "selecionar", "não indicado", "nao indicado")
        valid = [
            o for o in opts
            if str(o.get("value") or "").strip()
            and not any(p in str(o.get("label") or "").lower() for p in placeholder)
        ]
        for opt in valid:
            if wanted == str(opt.get("value") or "").strip().lower() or wanted == str(opt.get("label") or "").strip().lower():
                await locator.select_option(value=opt["value"], timeout=timeout)
                return str(opt.get("label") or opt.get("value"))
        for opt in valid:
            label = str(opt.get("label") or "").strip().lower()
            opt_value = str(opt.get("value") or "").strip().lower()
            if wanted and label and (wanted in label or wanted in opt_value or label in wanted):
                await locator.select_option(value=opt["value"], timeout=timeout)
                return str(opt.get("label") or opt.get("value"))
        if len(valid) == 1:
            await locator.select_option(value=valid[0]["value"], timeout=timeout)
            return str(valid[0].get("label") or valid[0]["value"])
        raise ValueError(f"opção '{value}' não encontrada entre {len(opts)} opções")

    async def _associated_time_input(
        self, locator, prefer_empty: bool = False, index: int = 0
    ) -> tuple[str, object] | None:
        """Devolve (ref, locator) do campo HH:mm do seletor de horário (ou o enésimo campo do formulário)."""
        snap = await self.snapshot()
        info = await locator.evaluate(
            """el => {
              const box = el.closest('cgm-time-picker, [class*="time-picker"]') || el.parentElement;
              const inp = box && box.querySelector('input[placeholder="HH:mm"]');
              return inp ? {ref: inp.getAttribute('data-gk') || ''} : null;
            }"""
        )
        form_refs: list[str] = [
            str(e.get("ref") or "")
            for e in (snap.get("elements") or [])
            if e.get("role") == "textbox" and e.get("placeholder") == "HH:mm" and e.get("ref")
        ]
        candidates: list[str] = list(form_refs)
        if isinstance(info, dict) and info.get("ref") and str(info["ref"]) not in candidates:
            candidates.append(str(info["ref"]))
        if prefer_empty:
            for ref in form_refs:
                loc = self.page.locator(f"[data-gk='{ref}']").first
                try:
                    if not str(await loc.input_value()).strip():
                        return ref, loc
                except Exception:
                    continue
        if candidates:
            ref = candidates[min(max(0, index), len(candidates) - 1)] if index else candidates[0]
            return ref, self.page.locator(f"[data-gk='{ref}']").first
        return None

    async def _perform_agent_action(
        self, action: dict[str, object], allow_mutations: bool = True
    ) -> tuple[bool, str]:
        kind = str(action.get("type") or "").strip().lower()
        try:
            if kind == "goto":
                target = str(action.get("path") or action.get("target") or "").strip()
                if not target:
                    return False, "goto sem path"
                if any(marker in target.lower() for marker in ("/login", "/logout")):
                    return False, "navegação de login/logout bloqueada (sessão já autenticada)"
                await self.page.goto(self._url(target), wait_until="domcontentloaded", timeout=30000)
                await self._idle(timeout=4000)
                return True, f"goto {self.page.url}"
            if kind == "click":
                ref = str(action.get("ref") or "").strip()
                if not ref:
                    return False, "click sem ref"
                locator = self.page.locator(f"[data-gk='{ref}']").first
                await locator.scroll_into_view_if_needed(timeout=5000)
                is_time_icon = await locator.evaluate(
                    "el => /time-icon-button/.test(String(el.className||''))"
                )
                is_time_input = await locator.evaluate(
                    "el => el.tagName.toLowerCase() === 'input' && (el.getAttribute('placeholder')||'').trim() === 'HH:mm'"
                )
                if is_time_input is True:
                    return False, f"click {ref} bloqueado: campo de texto HH:mm usa fill, não click"
                if is_time_icon is True:
                    pair = await self._associated_time_input(locator, prefer_empty=True)
                    if pair is not None:
                        input_ref, input_loc = pair
                        label = str(await locator.evaluate(
                            "el => (el.getAttribute('aria-label')||el.getAttribute('title')||'').toLowerCase()"
                        ))
                        current = str(await input_loc.input_value())
                        default_value = "07:00" if "recolha" in label else ("14:00" if "entrega" in label else "08:00")
                        value = current if re.fullmatch(r"\d{1,2}:\d{2}", current or "") else default_value
                        await input_loc.fill(value, timeout=8000)
                        expanded = await locator.get_attribute("aria-expanded")
                        if expanded == "true":
                            await locator.click(timeout=5000)
                            await self.page.wait_for_timeout(120)
                        return True, f"click {ref} -> fill {input_ref}={value} (campo HH:mm do seletor de horário)"
                is_edit = await locator.evaluate(
                    "el => /editar|alterar/i.test((el.getAttribute('aria-label')||'') + ' ' + (el.getAttribute('title')||'') + ' ' + (el.innerText||''))"
                )
                url_before = self.page.url
                await locator.click(timeout=10000)
                if is_edit is True:
                    try:
                        await self.page.wait_for_function(
                            "(u) => location.href !== u", arg=url_before, timeout=4500
                        )
                    except Exception:
                        pass
                await self.page.wait_for_timeout(180)
                await self._idle(timeout=2500)
                detail = f"click {ref}"
                if self.page.url != url_before:
                    detail += f" -> {self.page.url}"
                try:
                    expanded = await locator.get_attribute("aria-expanded")
                except Exception:
                    expanded = None
                if expanded is not None:
                    detail += f" [aria-expanded={expanded}]"
                return True, detail
            if kind == "fill":
                ref = str(action.get("ref") or "").strip()
                value = str(action.get("value") or "")
                if not ref:
                    return False, "fill sem ref"
                locator = self.page.locator(f"[data-gk='{ref}']").first
                await locator.scroll_into_view_if_needed(timeout=5000)
                tag = (await locator.evaluate("el => el.tagName.toLowerCase()")).strip()
                if tag in ("button", "a"):
                    label = (await locator.evaluate(
                        "el => (el.getAttribute('aria-label')||el.getAttribute('title')||el.innerText||'').trim()"
                    ))
                    is_time_icon = await locator.evaluate(
                        "el => /time-icon-button/.test(String(el.className||''))"
                    )
                    if is_time_icon is True and re.fullmatch(r"\d{1,2}:\d{2}", value):
                        pair = await self._associated_time_input(
                            locator, index=int(action.get("_time_index") or 0)
                        )
                        if pair is not None:
                            input_ref, input_loc = pair
                            await input_loc.fill(value, timeout=8000)
                            expanded = await locator.get_attribute("aria-expanded")
                            if expanded == "true":
                                await locator.click(timeout=5000)
                                await self.page.wait_for_timeout(120)
                            return True, f"fill {input_ref}={value} (via botão de horário {ref})"
                    hint = ""
                    try:
                        snap = await self.snapshot()
                        time_inputs = [
                            str(e.get("ref"))
                            for e in (snap.get("elements") or [])
                            if e.get("role") == "textbox" and e.get("placeholder") == "HH:mm"
                        ]
                        if time_inputs:
                            hint = " Usa o campo de texto HH:mm (" + ", ".join(time_inputs) + ")."
                    except Exception:
                        pass
                    return False, (
                        f"fill bloqueado: ref {ref} é <{tag}> ('{str(label)[:60]}'), não é campo de texto."
                        + hint
                    )
                if (await locator.evaluate("el => (el.type || '').toLowerCase() === 'password'")) is True:
                    return False, "preenchimento de campo de palavra-passe bloqueado (sessão já autenticada)"
                if tag == "select":
                    chosen = await self._select_option(locator, value)
                    return True, f"select {ref}={chosen[:60]}"
                input_type = (await locator.evaluate("el => (el.type || '').toLowerCase()")).strip()
                if input_type == "checkbox":
                    if value.lower() in ("true", "1", "yes", "sim", "on"):
                        await locator.check(timeout=8000)
                    else:
                        await locator.uncheck(timeout=8000)
                    return True, f"checkbox {ref}={value}"
                if input_type == "number":
                    match = re.search(r"-?\d+(?:[.,]\d+)?", value)
                    if match:
                        value = match.group(0).replace(",", ".")
                elif input_type == "tel" and re.search(r"[A-Za-z]", value):
                    converted = re.sub(r"[A-Za-z]", lambda m: str(ord(m.group(0)) % 10), value)
                    digits = re.sub(r"\D", "", converted)
                    if converted.strip().startswith("+"):
                        value = "+" + digits[:12]
                    elif len(digits) > 9 and digits.startswith("9"):
                        value = digits[:9]
                    else:
                        value = digits
                await locator.fill(value, timeout=10000)
                return True, f"fill {ref}={value[:60]}"
            if kind == "fill_form":
                fields = action.get("fields")
                if not isinstance(fields, list) or not fields:
                    return False, "fill_form sem fields"
                done_parts: list[str] = []
                errors: list[str] = []
                time_fill_index = 0
                for field in fields[:20]:
                    if not isinstance(field, dict):
                        continue
                    sub_kind = str(field.get("kind") or field.get("type") or "fill").strip().lower()
                    if sub_kind not in ("fill", "select"):
                        sub_kind = "fill"
                    sub_action = {
                        "type": sub_kind,
                        "ref": field.get("ref", ""),
                        "value": field.get("value", ""),
                        "_time_index": time_fill_index,
                    }
                    sub_ok, sub_detail = await self._perform_agent_action(
                        sub_action,
                        allow_mutations=allow_mutations,
                    )
                    if sub_ok:
                        done_parts.append(sub_detail)
                        if sub_kind == "fill" and re.search(r"=\d{1,2}:\d{2}(?:\s|$)", sub_detail):
                            time_fill_index += 1
                    else:
                        errors.append(sub_detail)
                if errors and not done_parts:
                    return False, f"fill_form falhou: {'; '.join(errors[:3])}"
                summary = f"fill_form ({len(done_parts)}/{len(fields)} campos): {', '.join(done_parts[:4])}"
                if errors:
                    summary += f" [avisos: {'; '.join(errors[:2])}]"
                return len(errors) == 0, summary
            if kind == "select":
                ref = str(action.get("ref") or "").strip()
                value = str(action.get("value") or "")
                if not ref:
                    return False, "select sem ref"
                locator = self.page.locator(f"[data-gk='{ref}']").first
                await locator.scroll_into_view_if_needed(timeout=5000)
                chosen = await self._select_option(locator, value)
                return True, f"select {ref}={chosen[:60]}"
            if kind == "press":
                key = str(action.get("key") or "Enter")
                await self.page.keyboard.press(key)
                await self.page.wait_for_timeout(180)
                await self._idle(timeout=2500)
                return True, f"press {key}"
            if kind == "assert_text":
                expect = str(action.get("text") or action.get("expect") or "")
                if not expect:
                    return False, "assert_text sem texto"
                text = await self.page.inner_text("body")
                ok = expect.lower() in text.lower()
                return ok, f"texto '{expect[:80]}' presente: {ok}"
            if kind == "api_call":
                await self._sync_cookies()
                if self._http is None:
                    return False, "sem cliente HTTP"
                method = str(action.get("method") or "GET").upper()
                if not allow_mutations and method in ("POST", "PUT", "PATCH", "DELETE"):
                    return False, f"mutação {method} bloqueada (allow_mutations=false)"
                path = str(action.get("path") or action.get("target") or "")
                body = action.get("body") if isinstance(action.get("body"), dict) else None
                url = self._api_url(path)
                response = await self._http.request(
                    method, url, json=body, headers=self._auth_headers_for(url)
                )
                try:
                    self._last_json = response.json()
                except Exception:
                    self._last_json = {"status_code": response.status_code, "text": response.text[:1000]}
                ok = 200 <= response.status_code < 400
                return ok, f"{method} {url} -> {response.status_code}"
            if kind == "assert_json":
                expect = str(action.get("expect") or "")
                ok, detail = self._assert_json(
                    Step(type=StepType.ASSERT_JSON, target=str(action.get("path") or ""), expect=expect)
                )
                return ok, detail
            if kind == "wait":
                ms = max(0, min(int(float(action.get("ms") or 1000)), 5000))
                await self.page.wait_for_timeout(ms)
                return True, f"wait {ms}ms"
            return False, f"acao desconhecida: {kind}"
        except Exception as exc:
            return False, f"erro ({kind}): {exc}"

    async def _run_step(self, step: Step) -> tuple[bool, str]:
        try:
            if step.type == StepType.GOTO:
                await self.page.goto(self._url(step.target), wait_until="domcontentloaded")
                await self._idle()
                return True, f"goto {self.page.url}"
            if step.type == StepType.FILL:
                await self.page.fill(step.target, step.value)
                return True, f"fill {step.target}"
            if step.type == StepType.CLICK:
                await self.page.click(step.target)
                await self._idle()
                return True, f"click {step.target}"
            if step.type == StepType.PRESS:
                await self.page.press(step.target or "body", step.value)
                return True, f"press {step.value}"
            if step.type == StepType.WAIT:
                ms = max(0, min(int(float(step.value or "1000")), 15000))
                await self.page.wait_for_timeout(ms)
                return True, f"wait {ms}ms"
            if step.type == StepType.ASSERT_TEXT:
                if not step.expect:
                    return False, "texto esperado vazio"
                if step.target:
                    text = await self.page.inner_text(step.target)
                else:
                    text = await self.page.inner_text("body")
                ok = step.expect in text
                return ok, f"'{step.expect}' presente: {ok}"
            if step.type == StepType.ASSERT_URL:
                if not step.expect:
                    return False, "URL esperada vazia"
                ok = step.expect in self.page.url
                return ok, f"url {self.page.url} contem '{step.expect}': {ok}"
            if step.type == StepType.API_CALL:
                await self._sync_cookies()
                url = self._api_url(step.target)
                method = step.method.upper()
                response = await self._http.request(
                    method, url, json=step.body, headers=self._auth_headers_for(url)
                )
                try:
                    self._last_json = response.json()
                except Exception:
                    self._last_json = {"status_code": response.status_code, "text": response.text}
                response.raise_for_status()
                return True, f"{method} {url} -> {response.status_code}"
            if step.type == StepType.ASSERT_JSON:
                return self._assert_json(step)
        except Exception as exc:
            return False, f"erro: {exc}"
        return False, "tipo de passo desconhecido"

    def _assert_json(self, step: Step) -> tuple[bool, str]:
        if self._last_json is None:
            return False, "sem resposta de API anterior"
        current = self._last_json
        try:
            for part in [p for p in step.target.split(".") if p]:
                current = current[int(part)] if isinstance(current, list) else current[part]
        except (KeyError, IndexError, ValueError, TypeError):
            return False, f"caminho {step.target} não encontrado"
        ok = str(current) == step.expect
        return ok, f"{step.target}={current} (esperado {step.expect})"

    async def _screenshot(self, name: str, full_page: bool = True) -> str:
        evidence_dir = self.run_dir / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        safe = self._slug(name)[:80]
        relative = f"evidence/{safe}.png"
        await self.page.screenshot(path=str(self.run_dir / relative), full_page=full_page)
        return relative

    async def _observed(self) -> str:
        try:
            title = await self.page.title()
            body = await self.page.inner_text("body")
        except Exception:
            title, body = "", ""
        return f"URL: {self.page.url}\nTITULO: {title}\nTEXTO:\n{body[:1800]}"

    async def run_case(self, case: TestCase) -> tuple[list[StepOutcome], list[Evidence], str]:
        outcomes: list[StepOutcome] = []
        action_steps = {StepType.GOTO, StepType.FILL, StepType.CLICK, StepType.PRESS}
        for index, step in enumerate(case.steps):
            if self._cancel_check is not None:
                self._cancel_check()
            ok, detail = await self._run_step(step)
            outcomes.append(
                StepOutcome(step_index=index, step_type=step.type.value, ok=ok, detail=detail)
            )
            if not ok and step.type in action_steps:
                break
        evidence: list[Evidence] = []
        try:
            path = await self._screenshot(case.id)
            evidence.append(Evidence(kind="screenshot", path=path, note="estado final"))
        except Exception:
            pass
        observed = await self._observed()
        return outcomes, evidence, observed

    async def run_agent_case(
        self,
        case: TestCase,
        llm: "object",
        max_steps: int = 12,
        allow_mutations: bool = True,
        routes: list[dict[str, str]] | None = None,
        unique_tag: str = "",
    ) -> tuple[list[StepOutcome], list[Evidence], str, dict[str, object] | None]:
        """Executa um caso de forma agentiva: observar -> decidir -> agir -> verificar.

        O LLM só escolhe a próxima ação; a execução real é feita pelo Playwright/HTTP.
        Nunca devolve PASS sem evidência observada (confirmação na UI ou mutação API 2xx).
        """
        outcomes: list[StepOutcome] = []
        evidence: list[Evidence] = []
        history: list[dict[str, object]] = []
        final: dict[str, object] | None = None
        last_assertion_ok = False
        saw_error_api = False
        case_api_start = len(self._api_calls)
        unique_tag = unique_tag or str(int(uuid4().hex[:6], 16) % 9000 + 1000)
        recent_sigs: list[tuple[str, str, str]] = []
        recent_fill_refs: list[str] = []

        def _is_crud_mutation_call(call: dict[str, object]) -> bool:
            method = str(call.get("method") or "").upper()
            status = int(call.get("status") or 0)
            path = str(call.get("path") or "").lower()
            if method not in ("POST", "PUT", "PATCH") or not (200 <= status < 300):
                return False
            non_crud = ("/auth/", "/validate", "/check", "/search", "/filter", "/lookup", "/preview")
            return not any(marker in path for marker in non_crud)

        if not hasattr(llm, "available") or not llm.available() or not hasattr(llm, "plan_agent_action"):
            observed = await self._observed()
            return outcomes, evidence, observed, None

        for index in range(max(1, max_steps)):
            if self._cancel_check is not None:
                self._cancel_check()
            snap = await self.snapshot()
            recent_api = self._api_calls[case_api_start:]
            action = await llm.plan_agent_action(
                case.title,
                case.expected,
                case.acceptance,
                snap,
                history,
                max_steps - index,
                allow_mutations=allow_mutations,
                routes=routes,
                recent_api=recent_api,
                unique_tag=unique_tag,
            )
            if not action:
                action = await llm.plan_agent_action(
                    case.title,
                    case.expected,
                    case.acceptance,
                    snap,
                    history,
                    max_steps - index,
                    allow_mutations=allow_mutations,
                    routes=routes,
                    recent_api=recent_api,
                    unique_tag=unique_tag,
                )
            if not action:
                llm_err = str(getattr(llm, "last_error", "") or "").strip()
                err_suffix = f" ({llm_err})" if llm_err else ""
                if last_assertion_ok and not saw_error_api:
                    final = {
                        "verdict": Verdict.PASS.value,
                        "reasoning": "Ações e asserções concluídas com evidência positiva antes de interrupção do LLM.",
                    }
                else:
                    final = {
                        "verdict": Verdict.UNVERIFIABLE.value,
                        "reasoning": f"Assistente LLM não devolveu uma próxima ação válida durante a execução{err_suffix}.",
                    }
                break

            kind = str(action.get("type") or "").lower()
            if kind == "done":
                raw_verdict = str(action.get("verdict") or "UNVERIFIABLE").upper()
                try:
                    verdict = Verdict(raw_verdict).value
                except ValueError:
                    verdict = Verdict.UNVERIFIABLE.value
                reasoning = str(action.get("reasoning") or action.get("reason") or "")
                all_case_calls = self._api_calls[case_api_start:]
                case_has_2xx_mut = any(_is_crud_mutation_call(c) for c in all_case_calls)
                mutations = [
                    c for c in all_case_calls
                    if str(c.get("method") or "").upper() in ("POST", "PUT", "PATCH", "DELETE")
                ]
                last_mutation = mutations[-1] if mutations else None
                mutation_confirmed = (
                    case_has_2xx_mut
                    and last_mutation is not None
                    and _is_crud_mutation_call(last_mutation)
                )
                confirmed = last_assertion_ok or mutation_confirmed
                if verdict == "PASS" and not confirmed:
                    verdict = "UNVERIFIABLE"
                    reasoning = (reasoning + " (sem confirmação observada do efeito; PASS rebaixado)").strip()
                final = {"verdict": verdict, "reasoning": reasoning}
                outcomes.append(
                    StepOutcome(step_index=index, step_type="done", ok=True, detail=f"done:{verdict}")
                )
                break

            if kind == "fill_form":
                sig = (
                    kind,
                    json.dumps(action.get("fields") or [], sort_keys=True, ensure_ascii=False)[:120],
                    "",
                )
            else:
                sig = (
                    kind,
                    str(action.get("ref") or action.get("path") or action.get("target") or ""),
                    str(action.get("value") or action.get("text") or "")[:40],
                )
            recent_sigs.append(sig)
            if kind == "fill":
                recent_fill_refs.append(str(action.get("ref") or ""))
            else:
                recent_fill_refs.clear()

            exact_loop = len(recent_sigs) >= 3 and len(set(recent_sigs[-3:])) == 1
            oscillating_fill = (
                len(recent_fill_refs) >= 4
                and bool(recent_fill_refs[-1])
                and len(set(recent_fill_refs[-4:])) == 1
            )
            if exact_loop or oscillating_fill:
                final = {
                    "verdict": Verdict.PARTIAL.value if outcomes else Verdict.UNVERIFIABLE.value,
                    "reasoning": "Execução interrompida por repetição da mesma ação sem progresso na interface.",
                }
                outcomes.append(
                    StepOutcome(step_index=index, step_type="loop_guard", ok=False, detail=f"loop detetado em {sig[0]} {sig[1]}")
                )
                break

            api_before = len(self._api_calls)
            ok, detail = await self._perform_agent_action(action, allow_mutations=allow_mutations)
            if kind == "goto":
                try:
                    await self._wait_content(2.5)
                except Exception:
                    pass
            new_calls = self._api_calls[api_before:]
            if new_calls:
                api_summary = ", ".join(
                    f"{c['method']} {c['path']} {c['status']}"
                    + (f" ({str(c['error'])[:110]})" if int(c.get("status") or 0) >= 400 and c.get("error") else "")
                    for c in new_calls[-4:]
                )
                detail = f"{detail} [API: {api_summary}]"
                for call in new_calls:
                    if int(call.get("status") or 0) >= 400:
                        saw_error_api = True

            should_shot = (
                kind in {"click", "press", "api_call", "assert_text", "assert_json", "goto", "fill_form"}
                and len(evidence) < 8
            )
            if should_shot:
                try:
                    shot = await self._screenshot(f"{case.id}_agent_{index:02d}_{kind}", full_page=False)
                    evidence.append(Evidence(kind="screenshot", path=shot, note=f"passo {index + 1}: {detail[:70]}"))
                except Exception:
                    pass
            if kind in {"assert_text", "assert_json"}:
                last_assertion_ok = bool(ok)

            outcomes.append(StepOutcome(step_index=index, step_type=kind or "agent", ok=ok, detail=detail))
            history.append(
                {
                    "action": {k: (v if k != "body" else "...") for k, v in action.items()},
                    "ok": ok,
                    "detail": detail[:300],
                    "url": getattr(self.page, "url", ""),
                }
            )

            recent_fails = [o for o in outcomes[-3:] if not o.ok]
            if len(recent_fails) >= 3:
                break

        if not evidence:
            try:
                shot = await self._screenshot(f"{case.id}_agent_final")
                evidence.append(Evidence(kind="screenshot", path=shot, note="estado final"))
            except Exception:
                pass

        observed = await self._observed()
        log_lines = [f"- [{'ok' if o.ok else 'fail'}] {o.step_type}: {o.detail}" for o in outcomes]
        observed = observed + "\n\nACOES_AGENT:\n" + "\n".join(log_lines[-20:])
        return outcomes, evidence, observed, final
