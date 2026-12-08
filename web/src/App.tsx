import {
  Activity,
  ClipboardCheck,
  FileCode,
  Layers,
  RefreshCw,
  Workflow,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { studioApi, subscribeStudioEvents } from './api';
import { ArchitectureTab } from './components/ArchitectureTab';
import { CodeExplorerTab } from './components/CodeExplorerTab';
import { EventStreamTab } from './components/EventStreamTab';
import {
  ApprovalModal,
  SettingsModal,
  UploadMarkdownModal,
} from './components/Modals';
import { PlanDagTab } from './components/PlanDagTab';
import { ReportTab } from './components/ReportTab';
import { Sidebar } from './components/Sidebar';
import { TopBar } from './components/TopBar';
import type {
  ArchitectureDoc,
  ProviderId,
  RecentRun,
  RunEventRecord,
  RunSummary,
  Settings,
  StudioState,
} from './types';

type TabId = 'stream' | 'architecture' | 'plan' | 'explorer' | 'report';

export function App() {
  const [state, setState] = useState<StudioState | null>(null);
  const [events, setEvents] = useState<RunEventRecord[]>([]);
  const [sseConnected, setSseConnected] = useState(false);
  const [activeTab, setActiveTab] = useState<TabId>('stream');

  // Form inputs
  const [docPath, setDocPath] = useState('');
  const [viewsPath, setViewsPath] = useState('');
  const [outputParent, setOutputParent] = useState('');
  const [provider, setProvider] = useState<ProviderId>('deepseek');
  const [baseUrl, setBaseUrl] = useState('https://api.deepseek.com');
  const [model, setModel] = useState('deepseek-v4-pro');
  const [apiKey, setApiKey] = useState('');
  const [rememberKey, setRememberKey] = useState(false);
  const [allowExecution, setAllowExecution] = useState(false);
  const initializedRef = useRef(false);

  // Selected run & preview artifacts
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedRunParent, setSelectedRunParent] = useState<string>('');
  const [runSummary, setRunSummary] = useState<RunSummary | null>(null);
  const [previewArch, setPreviewArch] = useState<ArchitectureDoc | null>(null);
  const [selectedFilePath, setSelectedFilePath] = useState<string | null>(null);

  // Modals & transient banners
  const [showSettings, setShowSettings] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [probeBusy, setProbeBusy] = useState(false);
  const [probeStatus, setProbeStatus] = useState<{ kind: 'ok' | 'err'; text: string } | null>(
    null
  );
  const [globalError, setGlobalError] = useState<string | null>(null);

  const syncFormFromState = useCallback((st: StudioState) => {
    if (initializedRef.current) return;
    initializedRef.current = true;
    setProvider(st.settings.provider);
    setBaseUrl(st.settings.base_url);
    setModel(st.settings.model);
    setOutputParent(st.default_output_parent);
    if (st.examples.length > 0) {
      const sf = st.examples.find((e) => e.id === 'space_fractions') || st.examples[0];
      setDocPath(sf.doc_path);
      setViewsPath(sf.views_path);
    }
    if (st.active_run_id) {
      setSelectedRunId(st.active_run_id);
      setSelectedRunParent(st.active_run_output_parent);
    } else if (st.recent_runs.length > 0) {
      setSelectedRunId(st.recent_runs[0].id);
      setSelectedRunParent(st.recent_runs[0].output_parent);
    }
  }, []);

  // Load initial state immediately over REST + subscribe once to SSE live events
  useEffect(() => {
    let unmounted = false;
    let cleanup: (() => void) | null = null;

    studioApi
      .getState()
      .then((st) => {
        if (unmounted) return;
        setState(st);
        syncFormFromState(st);
      })
      .catch((err: unknown) => {
        if (!unmounted) {
          setGlobalError(err instanceof Error ? err.message : String(err));
        }
      });

    subscribeStudioEvents({
      onSnapshot: (st, buffered) => {
        if (unmounted) return;
        setState(st);
        setEvents(buffered);
        syncFormFromState(st);
      },
      onRunEvent: (ev) => {
        if (unmounted) return;
        setEvents((prev) => {
          if (prev.length > 0 && prev[prev.length - 1].seq >= ev.seq) {
            return prev;
          }
          const next = [...prev, ev];
          return next.length > 3000 ? next.slice(-3000) : next;
        });
      },
      onState: (st) => {
        if (unmounted) return;
        setState(st);
        if (st.active_run_id) {
          setSelectedRunId(st.active_run_id);
          setSelectedRunParent(st.active_run_output_parent);
        }
      },
      onConnectionChange: (conn) => {
        if (!unmounted) setSseConnected(conn);
      },
    })
      .then((fn) => {
        if (unmounted) {
          fn();
        } else {
          cleanup = fn;
        }
      })
      .catch((err: unknown) => {
        if (!unmounted) {
          setGlobalError(err instanceof Error ? err.message : String(err));
        }
      });

    return () => {
      unmounted = true;
      if (cleanup) cleanup();
    };
  }, [syncFormFromState]);

  const refreshRunSummary = useCallback(async (runId: string, parentDir: string) => {
    try {
      const sum = await studioApi.getRunSummary(runId, parentDir || undefined);
      setRunSummary(sum);
    } catch {
      // Run folder may still be initializing
    }
  }, []);

  // Poll/refresh run summary when active run progresses or selection changes
  useEffect(() => {
    if (!selectedRunId) {
      setRunSummary(null);
      return;
    }
    refreshRunSummary(selectedRunId, selectedRunParent || outputParent);
  }, [
    selectedRunId,
    selectedRunParent,
    outputParent,
    events.length,
    state?.run_state,
    refreshRunSummary,
  ]);

  const handleProviderChange = (nextProv: ProviderId) => {
    setProvider(nextProv);
    setProbeStatus(null);
    if (!state) return;
    const presetUrl = state.provider_presets[nextProv] ?? '';
    setBaseUrl(presetUrl);
    if (nextProv === 'deepseek') {
      setModel('deepseek-v4-pro');
    } else if (nextProv === 'ollama') {
      setModel('qwen2.5-coder:14b');
    } else if (nextProv === 'openrouter') {
      setModel('nvidia/nemotron-3.5-super-vl:free');
    } else {
      setModel('');
    }
  };

  const handleTestConnection = async () => {
    setProbeBusy(true);
    setProbeStatus(null);
    try {
      const res = await studioApi.probeConnection(
        {
          provider,
          base_url: baseUrl,
          model,
          loop_cap_scale:
            provider === 'deepseek'
              ? 1.0
              : state?.settings.provider === provider
                ? state.settings.loop_cap_scale
                : 3.0,
        },
        apiKey
      );
      setProbeStatus({ kind: 'ok', text: res.message });
    } catch (err: unknown) {
      setProbeStatus({
        kind: 'err',
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setProbeBusy(false);
    }
  };

  const handleForgetKey = async () => {
    try {
      await studioApi.forgetKey(provider);
      const st = await studioApi.getState(outputParent);
      setState(st);
      setProbeStatus({ kind: 'ok', text: `Cleared saved Windows DPAPI key for ${provider}.` });
    } catch (err: unknown) {
      setGlobalError(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePreviewArchitecture = async () => {
    if (!docPath.trim() || !viewsPath.trim()) {
      setGlobalError('Select Architecture_Documentation.md and Architecture_View.md first.');
      return;
    }
    setGlobalError(null);
    setPreviewBusy(true);
    try {
      const res = await studioApi.previewPreprocess(docPath.trim(), viewsPath.trim());
      setPreviewArch(res.architecture);
      setActiveTab('architecture');
    } catch (err: unknown) {
      setGlobalError(err instanceof Error ? err.message : String(err));
    } finally {
      setPreviewBusy(false);
    }
  };

  const handleStartRun = async () => {
    setGlobalError(null);
    try {
      const scale =
        provider === 'deepseek'
          ? 1.0
          : state?.settings.provider === provider
            ? state.settings.loop_cap_scale
            : 3.0;
      const res = await studioApi.startRun({
        doc_path: docPath.trim(),
        views_path: viewsPath.trim(),
        output_parent: outputParent.trim(),
        settings: {
          provider,
          base_url: baseUrl.trim(),
          model: model.trim(),
          loop_cap_scale: scale,
        },
        api_key: apiKey.trim() || undefined,
        remember_key: rememberKey,
        allow_execution: allowExecution,
      });
      setEvents([]);
      setRunSummary(null);
      setSelectedFilePath(null);
      setState(res.state);
      setActiveTab('stream');
      if (res.warning) {
        setGlobalError(res.warning);
      }
    } catch (err: unknown) {
      setGlobalError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleStopRun = async () => {
    try {
      const res = await studioApi.stopRun();
      setState(res.state);
    } catch (err: unknown) {
      setGlobalError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveBudgets = async (partial: Partial<Settings>) => {
    const res = await studioApi.saveSettings({
      ...partial,
      provider,
      base_url: baseUrl,
      model,
    });
    setState(res.state);
  };

  const handleSelectRun = (run: RecentRun) => {
    setSelectedRunId(run.id);
    setSelectedRunParent(run.output_parent);
    setSelectedFilePath(null);
  };

  const handleResolveApproval = async (approved: boolean) => {
    if (!state?.pending_approval) return;
    try {
      await studioApi.resolveApproval(state.pending_approval.id, approved);
    } catch (err: unknown) {
      setGlobalError(err instanceof Error ? err.message : String(err));
    }
  };

  if (!state) {
    return (
      <div
        style={{
          height: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexDirection: 'column',
          gap: 12,
        }}
      >
        <div className="pulse-dot" style={{ width: 12, height: 12 }} />
        <div style={{ color: 'var(--text-secondary)' }}>
          Connecting to Architecture Code Agent Studio...
        </div>
        {globalError && <div className="banner rose">{globalError}</div>}
      </div>
    );
  }

  const isOfficialDraft =
    provider === 'deepseek' &&
    baseUrl.replace(/\/+$/, '') === 'https://api.deepseek.com' &&
    model.trim() === 'deepseek-v4-pro';

  const displayedArchitecture = runSummary?.architecture || previewArch;
  const filesCount = runSummary?.files.length || 0;

  return (
    <div className="studio-shell">
      <TopBar
        state={state}
        sseConnected={sseConnected}
        isOfficialDraft={isOfficialDraft}
        draftProvider={provider}
        draftModel={model}
        previewBusy={previewBusy}
        onPreviewArchitecture={handlePreviewArchitecture}
        onStartRun={handleStartRun}
        onStopRun={handleStopRun}
        onOpenSettings={() => setShowSettings(true)}
      />

      <div className="studio-body">
        <Sidebar
          state={state}
          docPath={docPath}
          viewsPath={viewsPath}
          outputParent={outputParent}
          provider={provider}
          baseUrl={baseUrl}
          model={model}
          apiKey={apiKey}
          rememberKey={rememberKey}
          allowExecution={allowExecution}
          selectedRunId={selectedRunId}
          probeStatus={probeStatus}
          probeBusy={probeBusy}
          onDocPathChange={setDocPath}
          onViewsPathChange={setViewsPath}
          onOutputParentChange={setOutputParent}
          onSelectPreset={(d, v) => {
            setDocPath(d);
            setViewsPath(v);
            setPreviewArch(null);
          }}
          onOpenUploadModal={() => setShowUpload(true)}
          onProviderChange={handleProviderChange}
          onBaseUrlChange={setBaseUrl}
          onModelChange={setModel}
          onApiKeyChange={setApiKey}
          onRememberKeyChange={setRememberKey}
          onAllowExecutionChange={setAllowExecution}
          onTestConnection={handleTestConnection}
          onForgetKey={handleForgetKey}
          onSelectRun={handleSelectRun}
        />

        <main className="workspace-pane">
          <div className="tab-bar">
            <div className="tabs-left">
              <button
                type="button"
                className={`tab-btn ${activeTab === 'stream' ? 'active' : ''}`}
                onClick={() => setActiveTab('stream')}
              >
                <Activity size={14} /> Live Activity
                <span className="tab-count">{events.length}</span>
              </button>

              <button
                type="button"
                className={`tab-btn ${activeTab === 'architecture' ? 'active' : ''}`}
                onClick={() => setActiveTab('architecture')}
              >
                <Layers size={14} /> Architecture X-Ray
                {displayedArchitecture && (
                  <span className="tab-count">
                    {displayedArchitecture.requirements.length} req •{' '}
                    {displayedArchitecture.diagrams.length} uml
                  </span>
                )}
              </button>

              <button
                type="button"
                className={`tab-btn ${activeTab === 'plan' ? 'active' : ''}`}
                onClick={() => setActiveTab('plan')}
              >
                <Workflow size={14} /> Plan & DAG
              </button>

              <button
                type="button"
                className={`tab-btn ${activeTab === 'explorer' ? 'active' : ''}`}
                onClick={() => setActiveTab('explorer')}
              >
                <FileCode size={14} /> Code Explorer
                <span className="tab-count">{filesCount}</span>
              </button>

              <button
                type="button"
                className={`tab-btn ${activeTab === 'report' ? 'active' : ''}`}
                onClick={() => setActiveTab('report')}
              >
                <ClipboardCheck size={14} /> Verification & Report
              </button>
            </div>

            {selectedRunId && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span className="pill" title={runSummary?.root || ''}>
                  Inspecting: {selectedRunId}
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() =>
                    refreshRunSummary(selectedRunId, selectedRunParent || outputParent)
                  }
                  title="Refresh run artifacts from disk"
                >
                  <RefreshCw size={12} />
                </button>
              </div>
            )}
          </div>

          <div className="tab-content">
            {globalError && (
              <div
                className="banner rose"
                style={{
                  marginBottom: 14,
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                }}
              >
                <span>{globalError}</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setGlobalError(null)}
                >
                  Dismiss
                </button>
              </div>
            )}

            {activeTab === 'stream' && <EventStreamTab events={events} />}
            {activeTab === 'architecture' && (
              <ArchitectureTab
                architecture={displayedArchitecture}
                onTriggerPreview={handlePreviewArchitecture}
              />
            )}
            {activeTab === 'plan' && (
              <PlanDagTab
                planData={runSummary?.plan || null}
                writtenFiles={runSummary?.files || []}
                onOpenFile={(p) => {
                  setSelectedFilePath(p);
                  setActiveTab('explorer');
                }}
              />
            )}
            {activeTab === 'explorer' && (
              <CodeExplorerTab
                runId={selectedRunId}
                outputParent={selectedRunParent || outputParent}
                files={runSummary?.files || []}
                selectedPath={selectedFilePath}
                onSelectPath={setSelectedFilePath}
              />
            )}
            {activeTab === 'report' && (
              <ReportTab
                verification={runSummary?.verification || null}
                reportMarkdown={runSummary?.report_markdown || null}
              />
            )}
          </div>
        </main>
      </div>

      {showSettings && (
        <SettingsModal
          initial={{ ...state.settings, provider, base_url: baseUrl, model }}
          onClose={() => setShowSettings(false)}
          onSave={handleSaveBudgets}
        />
      )}

      {showUpload && (
        <UploadMarkdownModal
          onClose={() => setShowUpload(false)}
          uploadFn={studioApi.uploadInputs}
          onUploaded={(d, v) => {
            setDocPath(d);
            setViewsPath(v);
            setPreviewArch(null);
          }}
        />
      )}

      {state.pending_approval && (
        <ApprovalModal
          approval={state.pending_approval}
          onResolve={handleResolveApproval}
        />
      )}
    </div>
  );
}
