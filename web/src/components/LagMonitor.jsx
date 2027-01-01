// Opt-in lag-spike diagnostics overlay: enabled from Settings ("Performance diagnostics", off by default).
// Tracks per-frame phase timings from CloudScene.frame() and browser PerformanceObserver longtask entries, keeping
// the last MAX_SPIKES spikes (> SPIKE_MS) and the worst frame in the last 5 s. No private photo data, captions,
// names, or IDs are ever recorded or copied.
import { useEffect, useRef, useState } from 'react';
import { t } from '../lib/i18n.js';
import './LagMonitor.css';

const SPIKE_MS = 50;
const MAX_SPIKES = 20;
const WORST_WINDOW_MS = 5000;
const UI_REFRESH_MS = 250;

const PHASES = [
  'controls',
  'map',
  'photosLook',
  'photosUpload',
  'photosPlace',
  'pixelRatio',
  'pick',
  'render',
];

const round1 = (v) => (Number.isFinite(v) ? Math.round(v * 10) / 10 : 0);

function phaseSummary(spike) {
  const parts = [];
  for (const key of PHASES) {
    const ms = spike[key];
    if (ms >= 1) parts.push(`${key} ${round1(ms)}`);
  }
  return parts.length ? parts.join(' · ') : `total ${round1(spike.total)}`;
}

/** Build an aggregate, privacy-safe diagnostics report object. */
export function buildLagReport({ info, form, dims, fps, worst5sMs, spikes, longTasks }) {
  return {
    generatedAt: new Date().toISOString(),
    form: form ?? null,
    dims: dims ?? null,
    quadCount: info?.quadCount ?? 0,
    viewport: info?.viewport ?? null,
    dpr: info?.dpr ?? 1,
    renderer: info?.renderer ?? 'unknown',
    fps: Number.isFinite(fps) ? Math.round(fps) : null,
    worst5sMs: round1(worst5sMs),
    spikes: spikes.map((s) => ({
      at: s.atIso,
      form: s.form,
      dims: s.dims,
      quads: `${s.quadsBefore}->${s.quadsAfter}`,
      frameGap: round1(s.frameGap),
      total: round1(s.total),
      controls: round1(s.controls),
      map: round1(s.map),
      photosLook: round1(s.photosLook),
      photosUpload: round1(s.photosUpload),
      photosPlace: round1(s.photosPlace),
      pixelRatio: round1(s.pixelRatio),
      pick: round1(s.pick),
      render: round1(s.render),
    })),
    longTasks: longTasks.map((task) => ({
      at: task.atIso,
      duration: round1(task.duration),
      form: task.form,
      dims: task.dims,
      quadCount: task.quadCount,
    })),
  };
}

function copyTextFallback(text) {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

export default function LagMonitor({ sceneRef, form, dims }) {
  const ctxRef = useRef({ form, dims });
  useEffect(() => {
    ctxRef.current = { form, dims };
  }, [form, dims]);

  const dataRef = useRef({
    fps: null,
    quadCount: 0,
    recent: [], // { at, ms } within WORST_WINDOW_MS
    spikes: [], // newest first, capped at MAX_SPIKES
    longTasks: [], // newest first, capped at MAX_SPIKES
    spikeSeq: 0,
    taskSeq: 0,
  });

  const [view, setView] = useState({ fps: null, worst5sMs: 0, quadCount: 0, spikes: [], longTasks: [] });
  const [copyState, setCopyState] = useState('idle');

  useEffect(() => {
    const scene = sceneRef?.current;
    if (!scene || typeof scene.setDiagnostics !== 'function') return undefined;
    const data = dataRef.current;

    const pushRefresh = () => {
      const cutoff = performance.now() - WORST_WINDOW_MS;
      while (data.recent.length && data.recent[0].at < cutoff) data.recent.shift();
      let worst = 0;
      for (const r of data.recent) if (r.ms > worst) worst = r.ms;
      setView((prev) => {
        const nextFps = Number.isFinite(data.fps) ? Math.round(data.fps) : null;
        const prevFps = Number.isFinite(prev.fps) ? Math.round(prev.fps) : null;
        const latestSpikeId = data.spikes[0]?.id ?? 0;
        const prevSpikeId = prev.spikes[0]?.id ?? 0;
        const latestTaskId = data.longTasks[0]?.id ?? 0;
        const prevTaskId = prev.longTasks[0]?.id ?? 0;
        if (
          prevFps === nextFps &&
          round1(prev.worst5sMs) === round1(worst) &&
          prev.quadCount === data.quadCount &&
          prev.spikes.length === data.spikes.length &&
          prevSpikeId === latestSpikeId &&
          prev.longTasks.length === data.longTasks.length &&
          prevTaskId === latestTaskId
        ) {
          return prev;
        }
        return {
          fps: data.fps,
          worst5sMs: worst,
          quadCount: data.quadCount,
          spikes: data.spikes.slice(),
          longTasks: data.longTasks.slice(),
        };
      });
    };

    const unsubscribe = scene.setDiagnostics((sample) => {
      const ms = Math.max(sample.total, sample.frameGap);
      data.fps = sample.fps;
      data.quadCount = sample.quadsAfter;
      data.recent.push({ at: sample.at, ms });
      if (sample.total > SPIKE_MS || sample.frameGap > SPIKE_MS) {
        const nowIso = new Date().toISOString();
        data.spikeSeq += 1;
        data.spikes.unshift({
          ...sample,
          id: data.spikeSeq,
          atIso: nowIso,
          timeLabel: nowIso.slice(11, 23),
          form: ctxRef.current.form,
          dims: ctxRef.current.dims,
        });
        if (data.spikes.length > MAX_SPIKES) data.spikes.length = MAX_SPIKES;
      }
    });

    let observer = null;
    try {
      if (typeof PerformanceObserver !== 'undefined' && PerformanceObserver.supportedEntryTypes?.includes('longtask')) {
        observer = new PerformanceObserver((list) => {
          const info = typeof scene.diagnosticsInfo === 'function' ? scene.diagnosticsInfo() : null;
          for (const entry of list.getEntries()) {
            const nowIso = new Date().toISOString();
            data.taskSeq += 1;
            data.longTasks.unshift({
              id: data.taskSeq,
              atIso: nowIso,
              timeLabel: nowIso.slice(11, 23),
              duration: entry.duration,
              form: ctxRef.current.form,
              dims: ctxRef.current.dims,
              quadCount: info?.quadCount ?? data.quadCount,
            });
            if (data.longTasks.length > MAX_SPIKES) data.longTasks.length = MAX_SPIKES;
          }
        });
        observer.observe({ type: 'longtask', buffered: false });
      }
    } catch {
      observer = null;
    }

    const timer = setInterval(pushRefresh, UI_REFRESH_MS);
    return () => {
      clearInterval(timer);
      unsubscribe();
      try {
        observer?.disconnect();
      } catch {
        // ignore disconnect failures on teardown
      }
    };
  }, [sceneRef]);

  const onClear = () => {
    const data = dataRef.current;
    data.recent = [];
    data.spikes = [];
    data.longTasks = [];
    setView((prev) => ({ ...prev, worst5sMs: 0, spikes: [], longTasks: [] }));
  };

  const onCopy = async () => {
    const scene = sceneRef?.current;
    const info = scene && typeof scene.diagnosticsInfo === 'function' ? scene.diagnosticsInfo() : null;
    const report = buildLagReport({
      info,
      form: ctxRef.current.form,
      dims: ctxRef.current.dims,
      fps: dataRef.current.fps,
      worst5sMs: view.worst5sMs,
      spikes: dataRef.current.spikes,
      longTasks: dataRef.current.longTasks,
    });
    const text = JSON.stringify(report, null, 2);
    let ok;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        ok = true;
      } else {
        ok = copyTextFallback(text);
      }
    } catch {
      ok = copyTextFallback(text);
    }
    setCopyState(ok ? 'copied' : 'failed');
    setTimeout(() => setCopyState('idle'), 2000);
  };

  const copyLabel = copyState === 'copied' ? t('lag.copied') : copyState === 'failed' ? t('lag.copyFailed') : t('lag.copy');

  return (
    <aside className="panel lag-monitor" aria-label={t('lag.title')} data-lag-monitor="1">
      <div className="lag-head">
        <span className="lag-title">{t('lag.title')}</span>
        <div className="lag-actions">
          <button type="button" className="btn lag-btn" onClick={onClear}>
            {t('lag.clear')}
          </button>
          <button type="button" className="btn lag-btn" onClick={onCopy}>
            {copyLabel}
          </button>
        </div>
      </div>
      <div className="lag-stats num">
        <span>
          {t('lag.fps')}: <strong>{Number.isFinite(view.fps) ? Math.round(view.fps) : '–'}</strong>
        </span>
        <span>
          {t('lag.worst')}: <strong data-warn={view.worst5sMs > SPIKE_MS ? '' : undefined}>{`${round1(view.worst5sMs)} ms`}</strong>
        </span>
        <span>
          {t('lag.quads')}: <strong>{view.quadCount}</strong>
        </span>
        {view.longTasks.length > 0 && (
          <span>
            {t('lag.longtasks')}: <strong>{view.longTasks.length}</strong>
          </span>
        )}
      </div>
      <div className="lag-list">
        {view.spikes.length === 0 ? (
          <p className="lag-empty">{t('lag.empty')}</p>
        ) : (
          view.spikes.slice(0, 6).map((s, i) => (
            <div className="lag-row num" key={`${s.atIso}-${i}`}>
              <div className="lag-row-head">
                <span className="lag-ms">{`${round1(Math.max(s.total, s.frameGap))} ms`}</span>
                <span className="lag-meta">{`${s.form ?? '–'} ${s.dims ?? ''}D · quads ${s.quadsBefore}→${s.quadsAfter}`}</span>
                <span className="lag-time">{s.timeLabel}</span>
              </div>
              <div className="lag-phases">{`gap ${round1(s.frameGap)} · ${phaseSummary(s)}`}</div>
            </div>
          ))
        )}
      </div>
    </aside>
  );
}
