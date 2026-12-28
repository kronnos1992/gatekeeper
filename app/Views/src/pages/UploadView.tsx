import { DragEvent, FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { ConfigInfo, deleteRun, getConfigInfo, listRuns, RunSummary } from "../lib/api";

interface Props {
  onStart: (form: FormData) => void;
  onOpenRun: (id: string) => void;
  error: string;
  submitting?: boolean;
}

const DECISION_LABELS: Record<string, string> = {
  APPROVE: "APROVAR",
  APPROVE_WITH_CONDITIONS: "COM CONDIÇÕES",
  REJECT: "RECUSAR",
  HOLD: "RETER",
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDate(iso: string): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("pt-PT", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso.slice(0, 16);
  }
}

interface DropzoneProps {
  label: string;
  hint: string;
  file: File | null;
  onSelect: (file: File | null) => void;
}

function PdfDropzone({ label, hint, file, onSelect }: DropzoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    const dropped = event.dataTransfer.files?.[0];
    if (dropped && dropped.name.toLowerCase().endsWith(".pdf")) {
      onSelect(dropped);
    }
  };

  return (
    <div className="field-block">
      <span className="field-label">{label}</span>
      <div
        className={`dropzone ${dragging ? "dropzone-active" : ""} ${file ? "dropzone-filled" : ""}`}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
      >
        <input
          ref={inputRef}
          type="file"
          accept="application/pdf"
          className="sr-only"
          onChange={(event) => onSelect(event.target.files?.[0] ?? null)}
        />
        {file ? (
          <div className="dropzone-file">
            <div className="dropzone-file-info">
              <span className="pdf-tag">PDF</span>
              <div className="dropzone-file-meta">
                <strong title={file.name}>{file.name}</strong>
                <span className="muted">{formatBytes(file.size)}</span>
              </div>
            </div>
            <button
              type="button"
              className="icon-clear"
              aria-label={`Remover ${label}`}
              onClick={(e) => {
                e.stopPropagation();
                onSelect(null);
                if (inputRef.current) inputRef.current.value = "";
              }}
            >
              &times;
            </button>
          </div>
        ) : (
          <div className="dropzone-empty">
            <span className="dropzone-title">Arraste o PDF ou clique para escolher</span>
            <span className="muted">{hint}</span>
          </div>
        )}
      </div>
    </div>
  );
}

export default function UploadView({ onStart, onOpenRun, error, submitting = false }: Props) {
  const [requirements, setRequirements] = useState<File | null>(null);
  const [activities, setActivities] = useState<File | null>(null);
  const [config, setConfig] = useState("");
  const [configInfo, setConfigInfo] = useState<ConfigInfo | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [historyQuery, setHistoryQuery] = useState("");
  const [url, setUrl] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [allowMutations, setAllowMutations] = useState(true);

  useEffect(() => {
    void getConfigInfo().then(setConfigInfo);
    void listRuns().then(setRuns);
  }, []);

  const configs = configInfo?.configs ?? [];
  const defaultLabel = configInfo?.name ? `Predefinida (${configInfo.name})` : "Predefinida";
  const urlPlaceholder = configInfo?.base_url || "https://sistema.exemplo.com/login";
  const ready = Boolean(requirements && activities && !submitting);

  const filteredRuns = useMemo(() => {
    const q = historyQuery.trim().toLowerCase();
    const list = q
      ? runs.filter(
          (r) =>
            r.id.toLowerCase().includes(q) ||
            (r.requirements_name || "").toLowerCase().includes(q) ||
            (r.decision || "").toLowerCase().includes(q) ||
            r.status.toLowerCase().includes(q)
        )
      : runs;
    return list.slice(0, 15);
  }, [runs, historyQuery]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!requirements || !activities || submitting) return;
    const form = new FormData();
    form.append("requirements", requirements);
    form.append("activities", activities);
    form.append("config", config);
    form.append("base_url", url);
    form.append("username", username);
    form.append("password", password);
    form.append("totp", totp);
    form.append("status_filter", statusFilter);
    form.append("allow_mutations", allowMutations ? "true" : "false");
    onStart(form);
  };

  const remove = async (id: string) => {
    try {
      await deleteRun(id);
      setRuns((prev) => prev.filter((item) => item.id !== id));
    } catch {
      /* ignorar erro silencioso */
    }
  };

  return (
    <div className="upload-layout">
      <section className="card">
        <div className="card-head">
          <h1>Nova avaliação de gatekeeping</h1>
          <p className="muted">
            Carregue o manual de requisitos e o relatório de atividades para validar a aplicação real com evidências.
          </p>
        </div>

        <form onSubmit={submit} className="upload-form">
          <div className="grid-2">
            <PdfDropzone
              label="Manual de requisitos (PDF)"
              hint="RAD ou especificação funcional"
              file={requirements}
              onSelect={setRequirements}
            />
            <PdfDropzone
              label="Atividades realizadas (PDF)"
              hint="Relatório técnico / entregas"
              file={activities}
              onSelect={setActivities}
            />
          </div>

          <div className="grid-2">
            <label>
              Configuração do sistema
              <select value={config} onChange={(event) => setConfig(event.target.value)}>
                <option value="">{defaultLabel}</option>
                {configs.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Estado dos itens a validar
              <input
                placeholder="Ex.: Em validação (vazio = todos)"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
              />
            </label>
          </div>

          <div className="grid-2">
            <label>
              Utilizador
              <input
                autoComplete="username"
                placeholder="Nome de utilizador ou e-mail"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
              />
            </label>
            <label>
              Palavra-passe
              <input
                type="password"
                autoComplete="current-password"
                placeholder="••••••••"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
          </div>

          <label className="toggle-card">
            <input
              type="checkbox"
              checked={allowMutations}
              onChange={(event) => setAllowMutations(event.target.checked)}
            />
            <span className="toggle-copy">
              <strong>Testes funcionais ativos (CRUD)</strong>
              <small className="muted">
                Permite ao agente criar/atualizar registos de teste com prefixo GKTEST e validar persistência real na UI e API.
              </small>
            </span>
          </label>

          <details className="advanced-box">
            <summary>Opções avançadas (URL personalizada e TOTP)</summary>
            <div className="grid-2 advanced-content">
              <label>
                URL do sistema (substitui a configuração)
                <input
                  type="url"
                  placeholder={urlPlaceholder}
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                />
              </label>
              <label>
                Código TOTP (2FA opcional)
                <input
                  placeholder="000000"
                  value={totp}
                  onChange={(event) => setTotp(event.target.value)}
                />
              </label>
            </div>
          </details>

          {error && <div className="error">{error}</div>}

          <div className="form-actions">
            <button type="submit" className="button primary-lg" disabled={!ready}>
              {submitting ? "A iniciar avaliação..." : "Iniciar avaliação"}
            </button>
          </div>
        </form>
      </section>

      <aside className="card history-card">
        <div className="history-header">
          <div>
            <h2>Execuções anteriores</h2>
            <p className="muted">{runs.length} registo(s) guardados</p>
          </div>
        </div>

        {runs.length > 3 && (
          <input
            type="search"
            className="search-input"
            placeholder="Filtrar por ID, ficheiro ou decisão..."
            value={historyQuery}
            onChange={(e) => setHistoryQuery(e.target.value)}
          />
        )}

        {filteredRuns.length === 0 ? (
          <div className="empty-state">
            <p className="muted">
              {runs.length === 0
                ? "Ainda não existem execuções registadas."
                : "Nenhuma execução corresponde ao filtro."}
            </p>
          </div>
        ) : (
          <ul className="history">
            {filteredRuns.map((item) => (
              <li key={item.id}>
                <div className="history-meta">
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => onOpenRun(item.id)}
                    title={item.requirements_name || item.id}
                  >
                    {item.requirements_name || item.id}
                  </button>
                  <div className="history-tags">
                    {item.decision ? (
                      <span className={`mini-badge dec-bg-${item.decision}`}>
                        {DECISION_LABELS[item.decision] || item.decision}
                      </span>
                    ) : (
                      <span className={`mini-badge status-bg-${item.status.toLowerCase()}`}>
                        {item.status}
                      </span>
                    )}
                    <span className="muted small-text">
                      {item.id}
                      {item.created_at ? ` · ${formatDate(item.created_at)}` : ""}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  className="button ghost small-btn"
                  onClick={() => void remove(item.id)}
                  aria-label={`Eliminar execução ${item.id}`}
                >
                  Eliminar
                </button>
              </li>
            ))}
          </ul>
        )}
      </aside>
    </div>
  );
}
