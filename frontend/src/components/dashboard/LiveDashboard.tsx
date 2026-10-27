import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, isAbortError, liveCameraUrl } from "../../services/api";
import { useTelemetry } from "../../services/useTelemetry";
import type { BandEnergy, DemoStatus, LiveInputs, LiveInputState, MachineHealthState, Modality, TelemetryPayload } from "../../types";
import { capitalise, errorMessage, formatDuration, healthTone, parseUtc } from "./format";
import "./dashboard.css";

const TITLES: Record<Modality, string> = { vibration: "Vibration", acoustic: "Sound", thermal: "Camera" };
const ORDER: Modality[] = ["vibration", "acoustic", "thermal"];
const TREND_POINTS = 240; // two minutes at two updates per second
const STALE_MS = 4000;
const FORM_KEY = "idealab.live.form";

interface Form { machine: string; microphone: string; camera: string; vibration: string; vibrationUrl: string; axis: string; seconds: string }
const EMPTY_FORM: Form = { machine: "Exhibition machine", microphone: "", camera: "", vibration: "", vibrationUrl: "socket://127.0.0.1:7007", axis: "2", seconds: "30" };

function loadForm(): Form {
  try {
    const saved = JSON.parse(window.localStorage.getItem(FORM_KEY) ?? "{}") as Partial<Form>;
    return { ...EMPTY_FORM, ...Object.fromEntries(Object.entries(saved).filter(([key, value]) => key in EMPTY_FORM && typeof value === "string")) };
  } catch {
    return EMPTY_FORM;
  }
}

interface TrendPoint { at: number; score: number }
interface LiveEvent { at: number; text: string; tone: string }

/** What the detector says about one sensor, from the backend's own per-sensor contribution. */
function verdict(modality: Modality, input: LiveInputState | undefined, health: MachineHealthState | null): { tone: string; text: string } {
  if (!input || input.state === "connecting") return { tone: "neutral", text: "Connecting" };
  if (input.state === "error") return { tone: "bad", text: "No signal" };
  const contribution = health?.modality_contributions[modality];
  if (input.state === "learning" || contribution === undefined) return { tone: "info", text: "Learning normal" };
  return contribution > 0 ? { tone: "warn", text: "Changed" } : { tone: "ok", text: "Normal" };
}

/** Plain names for the measured features. `std` repeats `rms` once the offset is removed, so it is left out. */
const FEATURE_NAMES: Record<string, string> = {
  rms: "level", kurtosis: "impacts (kurtosis)", crest_factor: "peak sharpness", skewness: "asymmetry", spectral_centroid: "average frequency",
  spectral_bandwidth: "frequency spread", spectral_flatness: "noisiness", mfcc_0: "loudness", mean_intensity: "brightness", max_intensity: "peak brightness",
  std_intensity: "contrast", hotspot_area_fraction: "bright area", gradient_mean: "edge detail",
};
const featureName = (name: string) => FEATURE_NAMES[name] ?? (name.startsWith("mfcc_") ? `tone ${name.slice(5)}` : name.replaceAll("_", " "));
const SILENT_LEVEL = 0.0003; // of full scale: only converter noise, as from a muted microphone

function changes(modality: Modality, health: MachineHealthState | null): string | null {
  const items = (health?.evidence ?? []).filter((item) => item.modality === modality && item.deviation !== null && item.feature !== "std").slice(0, 3);
  if (items.length === 0) return null;
  return items.map((item) => `${featureName(item.feature)} ${item.deviation! >= 0 ? "higher" : "lower"} (${Math.abs(item.deviation!).toFixed(0)}σ)`).join(", ");
}

// ---------------------------------------------------------------------- plots

/** Newest half second of signal as a min/max envelope. The scale only grows quickly and shrinks slowly, so size changes stay visible. */
function Waveform({ data, label }: { data: number[] | null; label: string }) {
  const [scale, setScale] = useState({ data: null as number[] | null, peak: 1e-4 });
  if (data !== null && data !== scale.data) {
    const peak = data.reduce((most, value) => Math.max(most, Math.abs(value)), 1e-4);
    setScale({ data, peak: Math.max(peak, scale.peak * 0.97) });
  }
  if (!data || data.length < 4) return <div className="plot" />;
  const count = Math.floor(data.length / 2);
  const x = (i: number) => (i / (count - 1)) * 300;
  const y = (v: number) => 45 - (v / scale.peak) * 42;
  const upper = Array.from({ length: count }, (_, i) => `${x(i).toFixed(1)},${y(data[i * 2 + 1]).toFixed(1)}`);
  const lower = Array.from({ length: count }, (_, i) => `${x(i).toFixed(1)},${y(data[i * 2]).toFixed(1)}`).reverse();
  return (
    <svg className="plot" viewBox="0 0 300 90" preserveAspectRatio="none" role="img" aria-label={label}>
      <line x1="0" x2="300" y1="45" y2="45" stroke="#cbd6e2" vectorEffect="non-scaling-stroke" />
      <polygon points={[...upper, ...lower].join(" ")} fill="#1d5fa8" stroke="#1d5fa8" strokeWidth="1" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

const frequency = (hz: number) => (hz >= 1000 ? `${Math.round(hz / 100) / 10}k` : String(Math.round(hz)));

/** Energy per octave band in decibels below the strongest band, down to -60 dB. */
function Bands({ bands, label }: { bands: BandEnergy[]; label: string }) {
  const used = bands.filter((band) => band.energy > 0);
  if (used.length === 0) return <div className="plot" />;
  const top = Math.max(...used.map((band) => band.energy));
  const slot = 200 / used.length;
  const width = Math.min(24, slot - 2);
  return (
    <svg className="plot" viewBox="0 0 200 92" preserveAspectRatio="xMinYMid meet" role="img" aria-label={label}>
      <line x1="0" x2="200" y1="78" y2="78" stroke="#cbd6e2" />
      {used.map((band, i) => {
        const db = 10 * Math.log10(band.energy / top);
        const height = Math.max(1, ((Math.max(db, -60) + 60) / 60) * 74);
        const left = i * slot + (slot - width) / 2;
        const r = Math.min(4, height, width / 2);
        return (
          <g key={band.center_frequency}>
            <title>{`${Math.round(band.center_frequency)} Hz band: ${db.toFixed(0)} dB relative to the strongest`}</title>
            <rect className="hit" x={i * slot} y="0" width={slot} height="78" fill="transparent" />
            <path className="bar-mark" fill="#1d5fa8" d={`M${left},78 V${78 - height + r} q0,${-r} ${r},${-r} H${left + width - r} q${r},0 ${r},${r} V78 Z`} />
            {i % 2 === 0 ? <text x={i * slot + slot / 2} y="89" fontSize="8.5" textAnchor="middle" fill="#475664">{frequency(band.center_frequency)}</text> : null}
          </g>
        );
      })}
    </svg>
  );
}

function Trend({ points }: { points: TrendPoint[] }) {
  const [hover, setHover] = useState<number | null>(null);
  if (points.length < 2) return <p className="muted note">The trend starts once normal has been learned.</p>;
  const x = (i: number) => (i / (TREND_POINTS - 1)) * 300;
  const y = (score: number) => 86 - (score / 100) * 80;
  const shown = hover === null ? null : points[Math.min(hover, points.length - 1)];
  const last = points[points.length - 1];
  return (
    <>
      <svg
        className="plot" viewBox="0 0 300 92" preserveAspectRatio="none" role="img" aria-label={`Health score trend, now ${Math.round(last.score)} of 100`}
        onPointerMove={(e) => { const box = e.currentTarget.getBoundingClientRect(); setHover(Math.max(0, Math.round(((e.clientX - box.left) / box.width) * (TREND_POINTS - 1)))); }}
        onPointerLeave={() => setHover(null)}
      >
        {[0, 50, 100].map((v) => <line key={v} x1="0" x2="300" y1={y(v)} y2={y(v)} stroke="#dbe3ec" vectorEffect="non-scaling-stroke" />)}
        {shown ? <line x1={x(points.indexOf(shown))} x2={x(points.indexOf(shown))} y1="6" y2="86" stroke="#475664" vectorEffect="non-scaling-stroke" /> : null}
        <polyline points={points.map((p, i) => `${x(i).toFixed(1)},${y(p.score).toFixed(1)}`).join(" ")} fill="none" stroke="#1d5fa8" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="plot-label num">{shown ? `${new Date(shown.at).toLocaleTimeString()}: ${Math.round(shown.score)}/100` : "Health score, last 2 minutes (lines at 0, 50 and 100)"}</div>
    </>
  );
}

// ------------------------------------------------------------------ component

export function LiveDashboard({ modeSwitch, onRecordedSession }: { modeSwitch: ReactNode; onRecordedSession: () => void }) {
  const [inputs, setInputs] = useState<LiveInputs | null>(null);
  const [form, setForm] = useState<Form>(loadForm);
  const [status, setStatus] = useState<DemoStatus | null>(null);
  const [online, setOnline] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [trend, setTrend] = useState<TrendPoint[]>([]);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [now, setNow] = useState(() => Date.now());
  const missed = useRef(0);

  const running = online !== false && Boolean(status?.running) && status?.mode === "live";

  const onPayload = useCallback((payload: TelemetryPayload) => {
    const at = parseUtc(payload.timestamp);
    const score = payload.health?.health_score;
    if (score != null) setTrend((points) => [...points, { at, score }].slice(-TREND_POINTS));
    if (payload.events.length > 0) {
      const added = payload.events.map((event): LiveEvent => event.type === "event_started"
        ? { at, text: `Alarm: ${ORDER.filter((m) => (payload.health?.modality_contributions[m] ?? 0) > 0).map((m) => TITLES[m].toLowerCase()).join(" and ") || "machine"} changed`, tone: event.status === "critical" ? "ev--bad" : "ev--warn" }
        : { at, text: "Back to normal", tone: "ev--ok" });
      setEvents((current) => [...added.reverse(), ...current].slice(0, 8));
    }
  }, []);
  const telemetry = useTelemetry({ machineId: status?.machine_id ?? null, enabled: running, reconnectMaxDelayMs: 3000, onPayload });

  const refreshInputs = useCallback(async () => {
    try {
      setInputs(await api.liveInputs({ timeoutMs: 20000 }));
    } catch (cause) {
      if (!isAbortError(cause)) setError(`Sensors could not be listed: ${errorMessage(cause)}`);
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      const next = await api.demoStatus({ timeoutMs: 8000 });
      missed.current = 0;
      setOnline(true);
      setStatus(next);
      if (next.running && next.mode === "demo") onRecordedSession();
    } catch {
      missed.current += 1;
      if (missed.current > 1) setOnline(false);
    }
  }, [onRecordedSession]);

  useEffect(() => {
    const first = window.setTimeout(() => { void refreshStatus(); void refreshInputs(); }, 0);
    const poll = window.setInterval(() => void refreshStatus(), 3000);
    const clock = window.setInterval(() => setNow(Date.now()), 1000);
    return () => { window.clearTimeout(first); window.clearInterval(poll); window.clearInterval(clock); };
  }, [refreshInputs, refreshStatus]);

  const set = (key: keyof Form) => (event: { target: { value: string } }) => { setForm((f) => ({ ...f, [key]: event.target.value })); setError(null); };

  // A remembered sensor that is not attached any more counts as not selected.
  const microphone = inputs?.microphones.some((m) => String(m.index) === form.microphone) ? form.microphone : "";
  const camera = inputs?.cameras.some((c) => String(c.index) === form.camera) ? form.camera : "";
  const vibration = form.vibration === "network" || inputs?.serial_ports.some((p) => p.port === form.vibration) ? form.vibration : "";

  const act = async (action: () => Promise<DemoStatus>) => {
    setBusy(true);
    setError(null);
    try {
      setStatus(await action());
      setOnline(true);
    } catch (cause) {
      setError(errorMessage(cause));
      void refreshStatus();
    } finally {
      setBusy(false);
    }
  };

  const start = () => {
    if (!microphone && !camera && !vibration) { setError("Select at least one sensor."); return; }
    const seconds = Number(form.seconds);
    if (!(seconds >= 10 && seconds <= 600)) { setError("Learning time must be 10 to 600 seconds."); return; }
    void act(async () => {
      const name = `Live: ${form.machine.trim() || EMPTY_FORM.machine}`;
      const machine = (await api.listMachines({ timeoutMs: 8000 })).find((m) => m.machine_name === name) ?? await api.createMachine({ machine_name: name }, { timeoutMs: 8000 });
      try { window.localStorage.setItem(FORM_KEY, JSON.stringify(form)); } catch { /* the choice is simply not remembered */ }
      setTrend([]);
      setEvents([]);
      return api.startLive({
        machine_id: machine.machine_id,
        microphone_device: microphone ? Number(microphone) : null,
        camera_index: camera ? Number(camera) : null,
        vibration_port: vibration === "network" ? form.vibrationUrl.trim() : vibration || null,
        vibration_axis: Number(form.axis),
        calibration_seconds: seconds,
      }, { timeoutMs: 15000 });
    });
  };
  const stop = () => void act(async () => { const next = await api.stopDemo({ timeoutMs: 15000 }); void refreshInputs(); return next; });
  const relearn = () => void act(async () => { const next = await api.relearnLive({ timeoutMs: 8000 }); setTrend([]); return next; });

  const latest = running ? telemetry.latest : null;
  const health = latest?.health ?? null;
  const states = latest?.inputs ?? {};
  const used = running ? ORDER.filter((m) => status?.sources?.[m]) : [];
  const learning = used.some((m) => states[m]?.state === "learning");
  const simulated = used.some((m) => states[m]?.simulated);
  const silent = running && telemetry.lastMessageAt !== null && now - telemetry.lastMessageAt > STALE_MS;
  const elapsed = running && status?.started_at ? now - parseUtc(status.started_at) : null;
  const locked = running || busy;
  const lost = used.filter((m) => states[m]?.state === "error").map((m) => TITLES[m].toLowerCase());
  const monitoring = health !== null && health.status !== "unknown";

  return (
    <div className="dash">
      <header className="bar">
        <div className="bar-title">Multimodal Machine Health Monitoring and Anomaly Detection</div>
        <span className="badge">LIVE MODE</span>
        {simulated ? <span className="badge badge--sim">SIMULATED SENSOR</span> : null}
        {modeSwitch}
        <div className="bar-state">
          <span className={"state " + (online ? "state--ok" : online === false ? "state--bad" : "")}>Backend: {online ? "Online" : online === false ? "Unreachable" : "Checking"}</span>
          <span className={"state " + (running ? "state--ok" : "")}>{running ? "Monitoring" : "Stopped"}</span>
        </div>
      </header>

      {online === false ? <p className="alert" role="alert">Backend cannot be reached. Is its window still open?</p> : null}
      {silent ? <p className="alert" role="alert">No new data; the values shown are out of date.</p> : null}
      {telemetry.error?.kind === "invalid_payload" ? <p className="alert" role="alert">A malformed telemetry message was ignored.</p> : null}
      {inputs && !inputs.enabled ? <p className="alert" role="alert">Live mode is switched off on this server. Start the project with start_all.bat to use sensors.</p> : null}

      <main className="grid">
        <section className="panel input" aria-labelledby="live-input-title">
          <div className="panel-head"><h2 id="live-input-title">Sensors</h2></div>
          <label className="field"><span>Machine name</span><input type="text" value={form.machine} maxLength={80} onChange={set("machine")} disabled={locked} /></label>
          <label className="field">
            <span>Vibration sensor</span>
            <select className={vibration ? "is-set" : undefined} value={vibration} onChange={set("vibration")} disabled={locked}>
              <option value="">None</option>
              {inputs?.serial_ports.map((p) => <option key={p.port} value={p.port}>{p.name}</option>)}
              <option value="network">Network address</option>
            </select>
          </label>
          {vibration === "network" ? <label className="field"><span>Address</span><input type="text" value={form.vibrationUrl} onChange={set("vibrationUrl")} disabled={locked} /></label> : null}
          {vibration ? (
            <label className="field"><span>Vibration direction</span>
              <select value={form.axis} onChange={set("axis")} disabled={locked}><option value="0">X axis</option><option value="1">Y axis</option><option value="2">Z axis</option></select>
            </label>
          ) : null}
          <label className="field">
            <span>Microphone</span>
            <select className={microphone ? "is-set" : undefined} value={microphone} onChange={set("microphone")} disabled={locked}>
              <option value="">None</option>
              {inputs?.microphones.map((m) => <option key={m.index} value={m.index}>{m.name}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Camera</span>
            <select className={camera ? "is-set" : undefined} value={camera} onChange={set("camera")} disabled={locked}>
              <option value="">{inputs && inputs.cameras.length === 0 && !running ? "None found" : "None"}</option>
              {inputs?.cameras.map((c) => <option key={c.index} value={c.index}>{c.name}</option>)}
            </select>
          </label>
          <label className="field"><span>Learn normal for (seconds)</span><input type="number" min={10} max={600} value={form.seconds} onChange={set("seconds")} disabled={locked} /></label>
          <div className="actions">
            <button type="button" className="btn btn--primary" onClick={start} disabled={locked || !online || !inputs?.enabled}>Start</button>
            <button type="button" className="btn btn--stop" onClick={stop} disabled={busy || !running}>Stop</button>
          </div>
          <div className="actions">
            {running
              ? <button type="button" className="btn" onClick={relearn} disabled={busy}>Learn normal again</button>
              : <button type="button" className="btn" onClick={() => void refreshInputs()} disabled={busy}>Find sensors</button>}
          </div>
          {error ? <p className="error" role="alert">{error}</p> : null}
        </section>

        <section className="panel window" aria-labelledby="live-signal-title">
          <div className="panel-head">
            <h2 id="live-signal-title">Live signals</h2>
            <span className="push">Elapsed <strong className="num">{elapsed !== null ? formatDuration(elapsed) : "--:--"}</strong></span>
          </div>
          {!running ? <div className="stage"><div className="stage-note">Select the sensors, let the machine run normally, and press Start</div></div> : null}
          {states.thermal && (states.thermal.state === "learning" || states.thermal.state === "monitoring")
            ? <img className="live-camera" src={`${liveCameraUrl()}?session=${encodeURIComponent(status?.session_id ?? "")}`} alt="Live camera picture" /> : null}
          {used.map((modality) => {
            const input = states[modality];
            const block = modality === "vibration" ? latest?.vibration : modality === "acoustic" ? latest?.acoustic : null;
            return (
              <div className="signal" key={modality}>
                <div className="signal-head">
                  <strong>{TITLES[modality]}</strong>
                  {input?.sample_rate ? <span className="muted num">{Math.round(input.sample_rate).toLocaleString()} samples/s</span> : null}
                  {block ? <span className="muted num">level {block.rms.toPrecision(3)}{modality === "vibration" ? " (sensor units)" : ""} &middot; strongest at {Math.round(block.dominant_frequency)} Hz</span> : null}
                  {modality === "thermal" && latest?.thermal ? <span className="muted num">brightness mean {latest.thermal.mean_intensity.toFixed(1)}, peak {latest.thermal.max_intensity.toFixed(0)} (0&ndash;255, not &deg;C)</span> : null}
                </div>
                {input?.state === "error" ? <p className="error">{input.detail}. Reconnecting&hellip;</p> : null}
                {modality === "acoustic" && block && block.rms < SILENT_LEVEL ? <p className="error">Almost no sound is arriving. The microphone may be muted.</p> : null}
                {!input || input.state === "connecting" ? <p className="muted note">Connecting&hellip;</p> : null}
                {block ? (
                  <div className="signal-plots">
                    <div><Waveform data={input?.waveform ?? null} label={`${TITLES[modality]} waveform`} /><div className="plot-label">Waveform, newest half second</div></div>
                    <div>{block.band_energies ? <Bands bands={block.band_energies.bands} label={`${TITLES[modality]} energy by frequency`} /> : null}<div className="plot-label">Energy by frequency (Hz), 60 dB range</div></div>
                  </div>
                ) : null}
              </div>
            );
          })}
        </section>

        <section className="panel output" aria-labelledby="live-output-title">
          <div className="panel-head"><h2 id="live-output-title">Machine condition</h2></div>
          <div className="live-hero" aria-live="polite">
            {!running ? <span className="muted">Not monitoring</span>
              : monitoring ? <><strong className={`pill pill--${healthTone(health.status)}`}>{capitalise(health.status)}</strong>{health.health_score !== null ? <span className="score num">{Math.round(health.health_score)}<span className="muted note"> /100</span></span> : null}</>
              : learning ? <strong className="pill pill--info">Learning normal</strong>
              : <span className="muted">Waiting for sensors</span>}
          </div>
          {monitoring && lost.length > 0 ? <p className="error">Judged without {lost.join(" and ")}: no signal.</p> : null}
          {used.map((modality) => {
            const input = states[modality];
            const result = verdict(modality, input, health);
            const reason = changes(modality, health);
            return (
              <div className="out" key={modality}>
                <div className="out-head"><span className="out-name">{TITLES[modality]}</span></div>
                <div className="out-main out-main--s"><strong className={`pill pill--${result.tone}`}>{result.text}</strong></div>
                {input?.state === "learning" ? <div className="learn" role="progressbar" aria-label={`Learning ${TITLES[modality].toLowerCase()}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(input.learned * 100)}><div style={{ width: `${input.learned * 100}%` }} /></div> : null}
                {reason ? <div className="out-meta muted">{capitalise(reason)}</div> : null}
              </div>
            );
          })}
          {running ? <div className="out"><Trend points={trend} /></div> : null}
          {events.length > 0 ? (
            <ul className="events">
              {events.map((event, i) => <li key={`${event.at}-${i}`} className={event.tone}><span className="num">{new Date(event.at).toLocaleTimeString()}</span> {event.text}</li>)}
            </ul>
          ) : null}
          <p className="muted out-foot">Compares the machine with its own learned normal state. It detects change; it does not name the fault.</p>
        </section>
      </main>
    </div>
  );
}
