import { useMemo, useState } from "react";
import { RunState, Verdict } from "../lib/api";

interface Props {
  run: RunState;
  onNew: () => void;
}

const DECISION_LABELS: Record<string, string> = {
  APPROVE: "APROVAR",
  APPROVE_WITH_CONDITIONS: "APROVAR COM CONDIÇÕES",
  REJECT: "RECUSAR",
  HOLD: "RETER",
};

export default function ReportView({ run, onNew }: Props) {
  const report = run.report;
  const decision = report?.decision ?? "HOLD";
  const results = report?.results ?? run.results;
  const [tab, setTab] = useState<"interactive" | "document">("interactive");
  const [filter, setFilter] = useState<string>("ALL");
  const [query, setQuery] = useState("");

  const counts = useMemo(() => {
    const map: Record<Verdict, number> = {
      PASS: 0,
      FAIL: 0,
      PARTIAL: 0,
      NOT_IMPLEMENTED: 0,
      BLOCKED: 0,
      UNVERIFIABLE: 0,
    };
    for (const r of results) {
      map[r.verdict] = (map[r.verdict] || 0) + 1;
    }
    return map;
  }, [results]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return results.filter((r) => {
      if (filter === "FUNC" && r.case_id.startsWith("UI-")) return false;
      if (filter === "UI" && !r.case_id.startsWith("UI-")) return false;
      if (filter !== "ALL" && filter !== "FUNC" && filter !== "UI" && r.verdict !== filter) {
        return false;
      }
      if (!q) return true;
      return (
        r.case_id.toLowerCase().includes(q) ||
        r.title.toLowerCase().includes(q) ||
        (r.reasoning || "").toLowerCase().includes(q)
      );
    });
  }, [results, filter, query]);

  const coveragePct = Math.round((report?.coverage ?? 0) * 100);

  return (
    <div className="stack">
      <section className="card">
        <div className={`banner decision-${decision}`}>
          <div className="banner-main">
            <span className="banner-kicker">Decisão de Gatekeeping</span>
            <strong className="banner-title">{DECISION_LABELS[decision] || decision}</strong>
          </div>
          <div className="banner-coverage">
            <span className="banner-kicker">Cobertura</span>
            <strong className="banner-title">{coveragePct}%</strong>
          </div>
        </div>

        <p className="summary-text">{report?.summary}</p>

        <div className="kpi-grid kpi-grid-6">
          <div className="kpi">
            <span className="kpi-val">{results.length}</span>
            <span className="kpi-lbl">Total</span>
          </div>
          <div className="kpi kpi-pass">
            <span className="kpi-val">{counts.PASS}</span>
            <span className="kpi-lbl">PASS</span>
          </div>
          <div className="kpi kpi-fail">
            <span className="kpi-val">{counts.FAIL}</span>
            <span className="kpi-lbl">FAIL</span>
          </div>
          <div className="kpi kpi-partial">
            <span className="kpi-val">{counts.PARTIAL}</span>
            <span className="kpi-lbl">PARTIAL</span>
          </div>
          <div className="kpi kpi-blocked">
            <span className="kpi-val">{counts.BLOCKED + counts.NOT_IMPLEMENTED}</span>
            <span className="kpi-lbl">Bloq. / N/Impl.</span>
          </div>
          <div className="kpi kpi-unverifiable">
            <span className="kpi-val">{counts.UNVERIFIABLE}</span>
            <span className="kpi-lbl">N/Verif.</span>
          </div>
        </div>

        <div className="actions-bar">
          <div className="actions">
            <a
              className="button"
              href={`/api/runs/${run.id}/report.pdf`}
              download={`relatorio-${run.id}.pdf`}
            >
              Descarregar PDF
            </a>
            <a
              className="button ghost"
              href={`/api/runs/${run.id}/report.html`}
              download={`relatorio-${run.id}.html`}
            >
              Descarregar HTML
            </a>
            <button type="button" className="button ghost" onClick={onNew}>
              Nova avaliação
            </button>
          </div>

          <div className="segmented" role="tablist" aria-label="Modo de visualização">
            <button
              type="button"
              className={tab === "interactive" ? "seg-active" : ""}
              onClick={() => setTab("interactive")}
            >
              Vista interativa
            </button>
            <button
              type="button"
              className={tab === "document" ? "seg-active" : ""}
              onClick={() => setTab("document")}
            >
              Documento HTML
            </button>
          </div>
        </div>
      </section>

      {tab === "interactive" ? (
        <section className="card">
          <div className="toolbar">
            <h2>Resultados detalhados ({filtered.length}/{results.length})</h2>
            <input
              type="search"
              className="search-input toolbar-search"
              placeholder="Pesquisar caso, título ou análise..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="chips">
            {[
              ["ALL", "Todos"],
              ["FUNC", "Funcionais"],
              ["UI", "Páginas UI"],
              ["PASS", "PASS"],
              ["FAIL", "FAIL"],
              ["PARTIAL", "PARTIAL"],
              ["BLOCKED", "BLOCKED"],
              ["NOT_IMPLEMENTED", "N/Impl."],
              ["UNVERIFIABLE", "N/Verif."],
            ].map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`chip ${filter === key ? "chip-active" : ""}`}
                onClick={() => setFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="report-cards">
            {filtered.map((item, idx) => (
              <article key={`${item.case_id}-${idx}`} className="report-item">
                <div className="report-item-head">
                  <div className="report-item-title">
                    <span className={`v v-${item.verdict}`}>{item.verdict}</span>
                    <strong>{item.case_id}</strong>
                    <span>{item.title}</span>
                  </div>
                  <span className="muted small-text">
                    {Math.round(item.confidence * 100)}% · {item.severity}
                  </span>
                </div>
                {item.reasoning && <p className="report-reasoning">{item.reasoning}</p>}
                {item.outcomes && item.outcomes.length > 0 && (
                  <details className="outcomes-box">
                    <summary>Passos executados ({item.outcomes.length})</summary>
                    <ol className="outcomes-list">
                      {item.outcomes.map((o) => (
                        <li key={o.step_index} className={o.ok ? "step-ok" : "step-fail"}>
                          <code>{o.step_type}</code> — {o.detail}
                        </li>
                      ))}
                    </ol>
                  </details>
                )}
                {item.evidence && item.evidence.length > 0 && (
                  <div className="thumb-grid">
                    {item.evidence.slice(0, 4).map((ev, eIdx) => (
                      <a
                        key={`${ev.path}-${eIdx}`}
                        href={`/runs/${run.id}/${ev.path}`}
                        target="_blank"
                        rel="noreferrer"
                        className="thumb"
                      >
                        <img
                          src={`/runs/${run.id}/${ev.path}`}
                          alt={ev.note || ev.kind}
                          loading="lazy"
                          decoding="async"
                        />
                        <span>{ev.note || ev.kind}</span>
                      </a>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
        </section>
      ) : (
        <section className="card iframe-card">
          <iframe
            title="Relatório"
            sandbox="allow-same-origin"
            loading="lazy"
            src={`/api/runs/${run.id}/report.html`}
          />
        </section>
      )}
    </div>
  );
}
