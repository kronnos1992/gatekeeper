# Gatekeeper

Valida funcionalidades descritas num PDF de requisitos contra um sistema real e emite um relatório de aceitação (HTML/PDF) com evidências e decisão de gatekeeping.

## Instalação

```bash
pip install -e ".[dev]"
playwright install chromium
```

> O Chromium do Playwright é necessário para navegar no sistema e gerar o PDF do relatório.
> Se não estiver instalado, a execução falha com instruções para o instalar.

## Utilização

```bash
gatekeeper              # abre a interface desktop (pywebview)
gatekeeper --server     # apenas API + interface web
gatekeeper --port 8080
```

Na interface, carregue os dois PDFs (requisitos e atividades), escolha a configuração e indique as credenciais de acesso ao sistema alvo. Também é possível usar a API diretamente:

```bash
curl -F requirements=@inputs/requirements.pdf -F activities=@inputs/activities.pdf \
     -F base_url=https://sistema.exemplo.com/login -F username=... -F password=... \
     http://127.0.0.1:8000/api/runs
```

Acompanhe o progresso via `GET /api/runs/{id}/events` (SSE) ou `GET /api/runs/{id}`. Para interromper: `POST /api/runs/{id}/cancel`.

## Configuração

As configurações ficam em `config/*.y*ml` (ver `config/system.example.yaml`). O ficheiro `config/system.yaml` é local e não é versionado. A configuração pode ser selecionada na interface ou pelo nome no campo `config` da API.

Campos principais de `auth`:

| Campo | Descrição |
| --- | --- |
| `login_url`, `username_field`, `password_field`, `submit_selector` | Formulário de login |
| `authenticated_selector` | Seletor CSS que confirma sessão autenticada |
| `post_login_url` | URL/destino após login (usado também para detetar autenticação) |
| `token_keys`, `token_json_fields` | Chaves de `localStorage` e campos JSON de onde extrair o token Bearer |
| `totp_field` | Seletor do código 2FA (opcional) |

## Variáveis de ambiente

| Variável | Predefinição | Descrição |
| --- | --- | --- |
| `GATEKEEPER_CONFIG` | `config/system.yaml` | Configuração predefinida |
| `GATEKEEPER_RUNS_DIR` | `runs/` | Diretório de execuções e evidências |
| `GATEKEEPER_WEB_DIST` | `app/Views/dist` | Frontend compilado |
| `GATEKEEPER_PORT` | livre | Porta do servidor local |
| `GATEKEEPER_MAX_UPLOAD_MB` | `20` | Tamanho máximo por PDF |
| `GATEKEEPER_MAX_CONCURRENT_RUNS` | `2` | Execuções paralelas |
| `GATEKEEPER_ALLOW_PRIVATE_TARGETS` | `0` | Permitir alvos locais/privados (apenas em testes) |
| `GATEKEEPER_LLM_API_KEY` / `GEMINI_API_KEY` / `OPENAI_API_KEY` | — | Ativa extração e julgamento assistido por LLM |
| `GATEKEEPER_LLM_MODEL` | `gemini-3.5-flash-lite` (Gemini) ou `gpt-4o-mini` | Modelo LLM |
| `GATEKEEPER_LLM_BASE_URL` | Gemini compat / OpenAI | Endpoint compatível OpenAI |

### Usar Gemini API

Copie `.env.example` para `.env` e defina a sua chave (ou exporte `GEMINI_API_KEY` no ambiente):

```bash
cp .env.example .env
# editar .env: GEMINI_API_KEY=<a sua chave>
```

Com `GEMINI_API_KEY`, o Gatekeeper usa automaticamente o endpoint compatível OpenAI do Gemini
(`https://generativelanguage.googleapis.com/v1beta/openai`) e o modelo `gemini-3.5-flash-lite`.
Se preferir outro modelo, defina `GATEKEEPER_LLM_MODEL`. O ficheiro `.env` está ignorado pelo git.

> **Segurança**: a chave é um segredo. Nunca a coloque em código, configs versionadas ou mensagens.
> Se foi partilhada ou exposta, revogue-a no [Google AI Studio](https://aistudio.google.com/apikey)
> e crie uma nova antes de configurar o `.env`. Restrinja a chave à Gemini API e defina quotas/alertas.

Sem chave LLM, o validador usa extração heurística de secções do PDF e vereditos determinísticos; requisitos sem asserções são classificados como `UNVERIFIABLE` em vez de `PASS`.

## Segurança

- O serviço escuta apenas em `127.0.0.1`.
- O parâmetro `config` aceita apenas nomes de ficheiros existentes em `config/`.
- URLs-alvo privadas/localhost são rejeitadas por predefinição (proteção SSRF).
- Uploads são limitados por tamanho e validados como PDF.
- `/runs` serve apenas `report.html`, `report.pdf` e `evidence/*`; `state.json` e os PDFs de entrada não são expostos.
- Palavras-passe não são persistidas em disco.

## Desenvolvimento

```bash
cd app/Views && npm install && npm run build   # recompilar frontend
pytest -q                                      # testes
pyinstaller build/gatekeeper.spec              # empacotar desktop
```

Para distribuir o executável com o Chromium incluído, coloque os browsers do Playwright em `build/playwright_browsers` antes de correr o PyInstaller; caso contrário, instale `playwright install chromium` na máquina de destino.
