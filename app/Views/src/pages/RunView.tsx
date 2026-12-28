import { memo, useEffect, useMemo, useState } from "react";
import { RunState, Status, TestResult, Verdict } from "../lib/api";

interface Props {
  run: RunState;
  onReset: () => void;
  onCancel: () => void;
}

const STAGES: { key: Status; label: string }[] = [
  { key: "INGESTING", label: "Ingestão" },
  { key: "EXECUTING", label: "Execução" },
  { key: "JUDGING", label: "Julgamento" },
  { key: "REPORTING", label: "Relatório" },
];

const STAGE_ORDER: Record<Status, number> = {
  PENDING: 0,
  INGESTING: 1,
  EXECUTING: 2,
  JUDGING: 3,
  REPORTING: 4,
  DONE: 5,
  FAILED: -1,
};

function formatElapsed(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

const ResultRow = memo(function ResultRow({ result }: { result: TestResult }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="result-item">
      <button
        type="button"
        className="result-row-btn"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
      >
        <span className={`v v-${result.verdict}`}>{result.verdict}</span>
        <span className="result-id">{result.case_id}</span>
        <span className="result-title">{result.title}</span>
        <span className="result-chevron" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
      </button>
      {open && result.reasoning && <div className="result-detail">{result.reasoning}</div>}
    </li>
  );
});

export default function RunView({ run, onReset, onCancel }: Props) {
  const failed = run.status === "FAILED";
  const [filter, setFilter] = useState<string>("ALL");
  const [query, setQuery] = useState("");
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (failed || run.status === "DONE") return;
    const start = Date.now();
    const timer = window.setInterval(() => {
      setElapsed(Math.floor((Date.now() - start) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [run.id, failed, run.status]);

  const counts = useMemo(() => {
    const map: Record<Verdict, number> = {
      PASS: 0,
      FAIL: 0,
      PARTIAL: 0,
      NOT_IMPLEMENTED: 0,
      BLOCKED: 0,
      UNVERIFIABLE: 0,
    };
    for (const r of run.results) {
      map[r.verdict] = (map[r.verdict] || 0) + 1;
    }
    return map;
  }, [run.results]);

  const filteredResults = useMemo(() => {
    const q = query.trim().toLowerCase();
    return run.results.filter((r) => {
      if (filter === "UI" && !r.case_id.startsWith("UI-")) return false;
      if (filter === "FUNC" && r.case_id.startsWith("UI-")) return false;
      if (filter !== "ALL" && filter !== "UI" && filter !== "FUNC" && r.verdict !== filter) {
        return false;
      }
      if (!q) return true;
      return (
        r.case_id.toLowerCase().includes(q) ||
        r.title.toLowerCase().includes(q) ||
        (r.reasoning || "").toLowerCase().includes(q)
      );
    });
  }, [run.results, filter, query]);

  const currentStage = STAGE_ORDER[run.status] ?? 0;

  return (
    <div className="stack">
      <section className="card">
        <div className="run-head">
          <div>
            <h1>{failed ? "Execução interrompida" : "A avaliar o sistema..."}</h1>
            <p className="muted">
              {run.requirements_name || run.id}
              {!failed && ` · Tempo decorrido: ${formatElapsed(elapsed)}`}
            </p>
          </div>
          {failed ? (
            <button type="button" className="button" onClick={onReset}>
              Nova avaliação
            </button>
          ) : (
            <button type="button" className="button danger" onClick={onCancel}>
              Cancelar avaliação
            </button>
          )}
        </div>

        <ol className="stepper" aria-label="Fases da execução">
          {STAGES.map((stage, idx) => {
            const stepNum = idx + 1;
            const done = !failed && currentStage > stepNum;
            const active = !failed && currentStage === stepNum;
            return (
              <li
                key={stage.key}
                className={`step ${done ? "step-done" : ""} ${active ? "step-active" : ""}`}
              >
                <span className="step-num">{done ? "✓" : stepNum}</span>
                <span className="step-label">{stage.label}</span>
              </li>
            );
          })}
        </ol>

        <div className="progress-meta">
          <strong>{run.message || "A aguardar..."}</strong>
          <span className="muted">{run.progress}%</span>
        </div>
        <div className="bar" role="progressbar" aria-valuenow={run.progress} aria-valuemin={0} aria-valuemax={100}>
          <div className={`fill ${failed ? "fill-failed" : ""}`} style={{ width: `${run.progress}%` }} />
        </div>

        {failed && <div className="error">{run.error || "Erro desconhecido"}</div>}

        <div className="kpi-grid">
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
      </section>

      {run.results.length > 0 && (
        <section className="card">
          <div className="toolbar">
            <h2>Resultados em tempo real ({filteredResults.length}/{run.results.length})</h2>
            <input
              type="search"
              className="search-input toolbar-search"
              placeholder="Pesquisar item..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="chips" role="tablist">
            {[
              ["ALL", "Todos"],
              ["FUNC", "Funcionais"],
              ["UI", "Páginas UI"],
              ["PASS", "PASS"],
              ["FAIL", "FAIL"],
              ["PARTIAL", "PARTIAL"],
              ["BLOCKED", "BLOCKED"],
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

          <ul className="results-list">
            {filteredResults.map((result, index) => (
              <ResultRow key={`${result.case_id}-${index}`} result={result} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
