import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { cancelRun, createRun, getRun, RunEvent, RunState } from "./lib/api";
import UploadView from "./pages/UploadView";

const RunView = lazy(() => import("./pages/RunView"));
const ReportView = lazy(() => import("./pages/ReportView"));

function readHashRunId(): string {
  const match = window.location.hash.match(/^#run=([a-zA-Z0-9_-]{1,64})$/);
  return match ? match[1] : "";
}

function writeHashRunId(id: string): void {
  const next = id ? `#run=${id}` : "";
  if (window.location.hash !== next) {
    window.history.replaceState(null, "", next || window.location.pathname);
  }
}

export default function App() {
  const [run, setRun] = useState<RunState | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const refresh = useCallback(async (id: string) => {
    try {
      const state = await getRun(id);
      setRun(state);
      writeHashRunId(state.id);
    } catch {
      setError("Falha ao atualizar o estado da execução");
    }
  }, []);

  useEffect(() => {
    const savedId = readHashRunId();
    if (!savedId) return;
    void getRun(savedId)
      .then((state) => setRun(state))
      .catch(() => writeHashRunId(""));
  }, []);

  const start = async (form: FormData) => {
    setError("");
    setSubmitting(true);
    try {
      const { id } = await createRun(form);
      const state = await getRun(id);
      setRun(state);
      writeHashRunId(id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const openRun = useCallback(
    async (id: string) => {
      setError("");
      await refresh(id);
    },
    [refresh]
  );

  const runId = run?.id ?? "";
  const isActive = Boolean(run && run.status !== "DONE" && run.status !== "FAILED");

  useEffect(() => {
    if (!runId || !isActive) return;
    let closed = false;
    const source = new EventSource(`/api/runs/${runId}/events`);
    let polling: number | undefined;

    const stop = () => {
      closed = true;
      source.close();
      if (polling !== undefined) {
        window.clearInterval(polling);
        polling = undefined;
      }
    };

    const startPolling = () => {
      if (closed) return;
      source.close();
      if (polling !== undefined) return;
      polling = window.setInterval(() => {
        void refresh(runId);
      }, 2000);
    };

    source.onmessage = (event) => {
      if (closed) return;
      try {
        const data = JSON.parse(event.data) as RunEvent;
        setRun((prev) =>
          prev && prev.id === runId
            ? {
                ...prev,
                status: data.status,
                progress: data.progress,
                message: data.message,
                error: data.error,
                results: data.results ?? prev.results,
              }
            : prev
        );
        if (data.status === "DONE" || data.status === "FAILED") {
          stop();
          void refresh(runId);
        }
      } catch {
        startPolling();
      }
    };
    source.onerror = () => {
      if (closed) return;
      startPolling();
    };

    return () => {
      stop();
    };
  }, [runId, isActive, refresh]);

  const reset = useCallback(() => {
    setRun(null);
    setError("");
    writeHashRunId("");
  }, []);

  const abort = useCallback(async () => {
    if (!run) return;
    try {
      await cancelRun(run.id);
      await refresh(run.id);
    } catch (err) {
      setError((err as Error).message);
    }
  }, [run, refresh]);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <button type="button" className="brand-btn" onClick={reset}>
            <span className="brand-icon" aria-hidden="true">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
                <path d="m9 12 2 2 4-4" />
              </svg>
            </span>
            <span className="brand-text">
              <strong>Gatekeeper</strong>
              <small>Validação Funcional e Aceitação</small>
            </span>
          </button>

          <div className="topbar-right">
            {run && (
              <>
                <span className={`status-pill status-${run.status.toLowerCase()}`}>
                  {isActive && <span className="dot-pulse" />}
                  {run.id} &middot; {run.status}
                </span>
                <button type="button" className="button ghost small-btn" onClick={reset}>
                  Nova avaliação
                </button>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="main-content">
        {!run ? (
          <UploadView onStart={start} onOpenRun={openRun} error={error} submitting={submitting} />
        ) : (
          <Suspense
            fallback={
              <div className="card loading-card">
                <div className="spinner" />
                <p className="muted">A carregar vista...</p>
              </div>
            }
          >
            {run.status === "DONE" ? (
              <ReportView run={run} onNew={reset} />
            ) : (
              <RunView run={run} onReset={reset} onCancel={abort} />
            )}
          </Suspense>
        )}
      </main>
    </div>
  );
}
