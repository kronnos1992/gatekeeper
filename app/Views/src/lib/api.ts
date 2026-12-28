export type Verdict =
  | "PASS"
  | "FAIL"
  | "PARTIAL"
  | "NOT_IMPLEMENTED"
  | "BLOCKED"
  | "UNVERIFIABLE";

export type Status =
  | "PENDING"
  | "INGESTING"
  | "EXECUTING"
  | "JUDGING"
  | "REPORTING"
  | "DONE"
  | "FAILED";

export interface Evidence {
  kind: string;
  path: string;
  note: string;
}

export interface StepOutcome {
  step_index: number;
  step_type: string;
  ok: boolean;
  detail: string;
}

export interface TestResult {
  case_id: string;
  title: string;
  verdict: Verdict;
  confidence: number;
  reasoning: string;
  severity: string;
  evidence: Evidence[];
  outcomes?: StepOutcome[];
}

export interface Report {
  run_id: string;
  system: string;
  decision: "APPROVE" | "APPROVE_WITH_CONDITIONS" | "REJECT" | "HOLD";
  summary: string;
  results: TestResult[];
  recommendations: string[];
  coverage: number;
}

export interface RunState {
  id: string;
  status: Status;
  progress: number;
  message: string;
  requirements_name: string;
  activities_name: string;
  results: TestResult[];
  report: Report | null;
  error: string;
}

export interface RunEvent {
  status: Status;
  progress: number;
  message: string;
  error: string;
  results?: TestResult[];
}

export interface RunSummary {
  id: string;
  status: Status;
  progress: number;
  message: string;
  requirements_name: string;
  activities_name: string;
  created_at: string;
  decision?: "APPROVE" | "APPROVE_WITH_CONDITIONS" | "REJECT" | "HOLD" | null;
}

export interface ConfigInfo {
  name: string;
  base_url: string;
  api_base: string;
  path: string;
  configs: string[];
}

export async function getConfigs(): Promise<string[]> {
  const response = await fetch("/api/configs");
  if (!response.ok) return [];
  const data = await response.json();
  return data.configs || [];
}

export async function getConfigInfo(): Promise<ConfigInfo | null> {
  const response = await fetch("/api/config");
  if (!response.ok) return null;
  return response.json();
}

export async function listRuns(): Promise<RunSummary[]> {
  const response = await fetch("/api/runs");
  if (!response.ok) return [];
  const data = await response.json();
  return data.runs || [];
}

export async function createRun(form: FormData): Promise<{ id: string }> {
  const response = await fetch("/api/runs", { method: "POST", body: form });
  if (!response.ok) {
    let detail = await response.text();
    try {
      detail = JSON.parse(detail).detail || detail;
    } catch {
      /* texto simples */
    }
    throw new Error(detail || "Falha ao criar a execução");
  }
  return response.json();
}

export async function getRun(id: string): Promise<RunState> {
  const response = await fetch(`/api/runs/${id}`);
  if (!response.ok) {
    throw new Error("Falha ao obter a execução");
  }
  return response.json();
}

export async function cancelRun(id: string): Promise<void> {
  const response = await fetch(`/api/runs/${id}/cancel`, { method: "POST" });
  if (!response.ok) {
    throw new Error("Falha ao cancelar a execução");
  }
}

export async function deleteRun(id: string): Promise<void> {
  const response = await fetch(`/api/runs/${id}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error("Falha ao eliminar a execução");
  }
}
