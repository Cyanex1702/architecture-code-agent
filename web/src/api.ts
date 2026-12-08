import type {
  ArchitectureDoc,
  ProjectFileContent,
  RunEventRecord,
  RunSummary,
  Settings,
  StudioState,
} from './types';

let cachedToken: string | null = null;

export async function getSessionToken(): Promise<string> {
  if (cachedToken) return cachedToken;
  const meta = document.querySelector('meta[name="aca-token"]');
  const metaToken = meta?.getAttribute('content')?.trim();
  if (metaToken) {
    cachedToken = metaToken;
    return metaToken;
  }
  const res = await fetch('/api/bootstrap');
  if (!res.ok) {
    throw new Error('Failed to bootstrap Studio session token.');
  }
  const data = (await res.json()) as { token: string };
  cachedToken = data.token;
  return data.token;
}

async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const token = await getSessionToken();
  const headers = new Headers(init?.headers || {});
  headers.set('X-ACA-Token', token);
  if (init?.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const res = await fetch(url, { ...init, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = (data && (data.error || data.message)) || `HTTP ${res.status}`;
    throw new Error(String(msg));
  }
  return data as T;
}

export const studioApi = {
  getState(outputParent?: string): Promise<StudioState> {
    const qs = outputParent ? `?output_parent=${encodeURIComponent(outputParent)}` : '';
    return apiJson<StudioState>(`/api/state${qs}`);
  },

  saveSettings(settings: Partial<Settings>, persist = true): Promise<{ ok: boolean; state: StudioState }> {
    return apiJson('/api/settings', {
      method: 'PUT',
      body: JSON.stringify({ settings, persist }),
    });
  },

  forgetKey(provider: string): Promise<{ ok: boolean; saved_keys: Record<string, boolean> }> {
    return apiJson('/api/key/forget', {
      method: 'POST',
      body: JSON.stringify({ provider }),
    });
  },

  probeConnection(settings: Partial<Settings>, apiKey: string): Promise<{
    ok: boolean;
    message: string;
    input_tokens: number;
    output_tokens: number;
  }> {
    return apiJson('/api/probe', {
      method: 'POST',
      body: JSON.stringify({ settings, api_key: apiKey }),
    });
  },

  previewPreprocess(docPath: string, viewsPath: string): Promise<{
    ok: boolean;
    architecture: ArchitectureDoc;
  }> {
    return apiJson('/api/preprocess', {
      method: 'POST',
      body: JSON.stringify({ doc_path: docPath, views_path: viewsPath }),
    });
  },

  uploadInputs(payload: {
    doc_name: string;
    doc_text: string;
    views_name: string;
    views_text: string;
  }): Promise<{ ok: boolean; doc_path: string; views_path: string }> {
    return apiJson('/api/upload-inputs', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  startRun(payload: {
    doc_path: string;
    views_path: string;
    output_parent: string;
    settings: Partial<Settings>;
    api_key?: string;
    remember_key?: boolean;
    allow_execution?: boolean;
  }): Promise<{ ok: boolean; warning?: string | null; state: StudioState }> {
    return apiJson('/api/run/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  stopRun(): Promise<{ ok: boolean; state: StudioState }> {
    return apiJson('/api/run/stop', { method: 'POST', body: '{}' });
  },

  resolveApproval(id: string, approved: boolean): Promise<{ ok: boolean }> {
    return apiJson('/api/run/approval', {
      method: 'POST',
      body: JSON.stringify({ id, approved }),
    });
  },

  getRunSummary(runId: string, outputParent?: string): Promise<RunSummary> {
    const qs = outputParent ? `?output_parent=${encodeURIComponent(outputParent)}` : '';
    return apiJson<RunSummary>(`/api/runs/${encodeURIComponent(runId)}/summary${qs}`);
  },

  getRunFile(runId: string, filePath: string, outputParent?: string): Promise<ProjectFileContent> {
    const params = new URLSearchParams({ path: filePath });
    if (outputParent) params.set('output_parent', outputParent);
    return apiJson<ProjectFileContent>(
      `/api/runs/${encodeURIComponent(runId)}/file?${params.toString()}`
    );
  },

  openRunFolder(runId: string, outputParent?: string): Promise<{ ok: boolean; opened: boolean }> {
    return apiJson(`/api/runs/${encodeURIComponent(runId)}/open-folder`, {
      method: 'POST',
      body: JSON.stringify({ output_parent: outputParent }),
    });
  },
};

export async function subscribeStudioEvents(handlers: {
  onSnapshot: (state: StudioState, events: RunEventRecord[]) => void;
  onRunEvent: (ev: RunEventRecord) => void;
  onState: (state: StudioState) => void;
  onConnectionChange: (connected: boolean) => void;
}): Promise<() => void> {
  const token = await getSessionToken();
  const es = new EventSource(`/api/events?token=${encodeURIComponent(token)}`);

  es.onopen = () => handlers.onConnectionChange(true);
  es.onerror = () => handlers.onConnectionChange(false);

  es.addEventListener('snapshot', (e) => {
    const parsed = JSON.parse((e as MessageEvent).data) as {
      state: StudioState;
      events: RunEventRecord[];
    };
    handlers.onSnapshot(parsed.state, parsed.events);
  });

  es.addEventListener('run_event', (e) => {
    const ev = JSON.parse((e as MessageEvent).data) as RunEventRecord;
    handlers.onRunEvent(ev);
  });

  es.addEventListener('state', (e) => {
    const st = JSON.parse((e as MessageEvent).data) as StudioState;
    handlers.onState(st);
  });

  return () => {
    es.close();
  };
}
