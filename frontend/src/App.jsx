import { useEffect, useState } from "react";
import About from "./About.jsx";

const STEPS = [
  { id: "validating", title: "Checking your link", description: "Making sure it points to a public file." },
  { id: "checking_ranges", title: "Checking the server", description: "Seeing whether it can send pieces at once." },
  { id: "downloading", title: "Getting your file", description: "Downloading in parts when the server allows it." },
  { id: "assembling", title: "Putting the pieces together", description: "Joining the downloaded parts in order." },
  { id: "ready", title: "Ready to save", description: "Handing the finished file to your browser." },
];

const STEP_INDEX = Object.fromEntries(STEPS.map((step, index) => [step.id, index]));

function formatBytes(value) {
  if (value == null) return "Not known";
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let amount = value / 1024;
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024;
    unit += 1;
  }
  return `${amount.toFixed(1)} ${units[unit]}`;
}

function formatDuration(seconds = 0) {
  const wholeSeconds = Math.floor(seconds);
  const minutes = Math.floor(wholeSeconds / 60);
  const remainder = wholeSeconds % 60;
  return minutes ? `${minutes}m ${remainder}s` : `${remainder}s`;
}

function formatSpeed(bytesPerSecond = 0) {
  return `${formatBytes(bytesPerSecond)}/s`;
}

async function responseError(response) {
  try {
    const body = await response.json();
    return typeof body.detail === "string" ? body.detail : "The request could not be completed.";
  } catch {
    return "The request could not be completed.";
  }
}

function wait(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

function getStepPercent(stepId, stage, job) {
  const currentIndex = STEP_INDEX[stage] ?? 0;
  const stepIndex = STEP_INDEX[stepId];

  if (job?.state === "failed") {
    if (stepIndex < currentIndex) return 100;
    if (stepIndex > currentIndex) return 0;
  } else if (stepIndex < currentIndex || job?.state === "complete") {
    return 100;
  }

  if (stepId === "validating") return 45;
  if (stepId === "checking_ranges") return job?.supports_ranges === null ? null : 100;
  if (stepId === "downloading") return job?.progress ?? null;
  if (stepId === "assembling") {
    if (job?.supports_ranges === false) return 100;
    if (!job?.assembly_total) return null;
    return Math.floor((job.assembly_downloaded / job.assembly_total) * 100);
  }
  if (stepId === "ready") return job?.state === "complete" ? 100 : null;
  return null;
}

function getStepState(stepId, stage, job, failedAt) {
  const activeStage = job?.state === "failed" ? failedAt || stage : stage;
  const currentIndex = STEP_INDEX[activeStage] ?? 0;
  const index = STEP_INDEX[stepId];

  if (job?.state === "failed" && index === currentIndex) return "failed";
  if (stepId === "assembling" && job?.supports_ranges === false) return "skipped";
  if (job?.state === "complete" || index < currentIndex) return "complete";
  if (index === currentIndex) return "active";
  return "waiting";
}

function StepRow({ step, stage, job, failedAt }) {
  const state = getStepState(step.id, stage, job, failedAt);
  const rawPercent = getStepPercent(step.id, stage, job);
  const percent = state === "failed" && rawPercent == null ? 0 : rawPercent;
  const isCurrent = state === "active";

  return (
    <li className={`step-row step-${state}`}>
      <span className="step-marker" aria-hidden="true">
        {state === "complete" ? "✓" : state === "skipped" ? "–" : state === "failed" ? "!" : ""}
      </span>
      <div className="step-body">
        <div className="step-heading">
          <strong>{step.title}</strong>
          <span className="step-state">
            {state === "complete" ? "Done" : state === "skipped" ? "Skipped" : state === "failed" ? "Failed" : isCurrent ? "In progress" : "Waiting"}
          </span>
        </div>
        <p>{step.description}</p>
        <progress
          max="100"
          value={percent ?? undefined}
          aria-label={`${step.title} progress`}
          className={isCurrent && percent == null ? "indeterminate" : ""}
        />
      </div>
    </li>
  );
}

function PartCard({ part }) {
  const percent = part.total ? Math.floor((part.downloaded / part.total) * 100) : null;
  const stateLabel = {
    queued: "Waiting",
    connecting: "Connecting",
    downloading: "Downloading",
    complete: "Done",
    failed: "Failed",
  }[part.state] || part.state;
  return (
    <div className="part-card">
      <div className="part-heading">
        <strong>{part.label}</strong>
        <span>{stateLabel}</span>
      </div>
      {part.start != null && (
        <p className="part-range">Bytes {part.start.toLocaleString()} - {part.end.toLocaleString()}</p>
      )}
      <progress max="100" value={percent ?? undefined} aria-label={`${part.label} progress`} />
      <p className="part-size">
        {formatBytes(part.downloaded)}{part.total != null ? ` of ${formatBytes(part.total)}` : ""}
      </p>
    </div>
  );
}

export default function App() {
  const [showAbout, setShowAbout] = useState(window.location.hash === "#about");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [stage, setStage] = useState("validating");
  const [job, setJob] = useState(null);
  const [error, setError] = useState("");
  const [failedAt, setFailedAt] = useState(null);

  useEffect(() => {
    const updatePage = () => setShowAbout(window.location.hash === "#about");
    window.addEventListener("hashchange", updatePage);
    return () => window.removeEventListener("hashchange", updatePage);
  }, []);

  if (showAbout) return <About />;

  async function startDownload(event) {
    event.preventDefault();
    if (busy) return;

    setBusy(true);
    setError("");
    setFailedAt(null);
    setStage("validating");
    setJob(null);
    let activeStage = "validating";
    let latestJob = null;

    try {
      const startResponse = await fetch("/api/downloads", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url.trim() }),
      });
      if (!startResponse.ok) {
        setFailedAt("validating");
        throw new Error(await responseError(startResponse));
      }
      const { id } = await startResponse.json();

      while (true) {
        const statusResponse = await fetch(`/api/downloads/${encodeURIComponent(id)}`);
        if (!statusResponse.ok) throw new Error(await responseError(statusResponse));
        const nextJob = await statusResponse.json();
        latestJob = nextJob;
        activeStage = nextJob.stage || "checking_ranges";
        setJob(nextJob);
        setStage(activeStage);

        if (nextJob.state === "failed") {
          setFailedAt(nextJob.stage || "checking_ranges");
          throw new Error(nextJob.error || "The download failed.");
        }
        if (nextJob.state === "complete") {
          window.location.assign(`/api/downloads/${encodeURIComponent(id)}/file`);
          return;
        }
        await wait(650);
      }
    } catch (requestError) {
      setFailedAt(latestJob?.stage || activeStage);
      setError(requestError.message || "The download failed.");
    } finally {
      setBusy(false);
    }
  }

  const parts = job?.parts || [];
  const statusJob = job || (error ? { state: "failed" } : null);
  const strategyLabel = job?.strategy === "parallel"
    ? `${job.connections} parallel connections`
    : job?.strategy === "single"
      ? "One connection (server does not support byte ranges)"
      : "Checking server support";

  return (
    <main className="page-shell">
      <section className="downloader-card" aria-labelledby="page-title">
        <header className="page-header">
          <div className="page-header-copy">
            <div className="eyebrow">nithin-cherry</div>
            <h1 id="page-title">Download a file</h1>
            <p className="intro">
              Paste a direct link.
            </p>
          </div>
          <a className="about-link" href="#about">About this project</a>
        </header>

        <form className="download-form" onSubmit={startDownload}>
          <label htmlFor="file-url">Link to your file</label>
          <div className="input-row">
            <input
              id="file-url"
              type="url"
              inputMode="url"
              autoComplete="url"
              placeholder="https://example.com/my-file.zip"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              disabled={busy}
              required
            />
            <button type="submit" disabled={busy || !url.trim()}>
              {busy ? "Working on it..." : "Download file"}
            </button>
          </div>
          <p className="hint">A direct link works best. It should start with http:// or https://.</p>
        </form>

        {(busy || job || error) && (
          <section className="work-panel" aria-live="polite">
            <div className="panel-heading">
              <div>
                <div className="eyebrow">DOWNLOAD STATUS</div>
                <h2>{error ? "Download did not finish" : job?.state === "complete" ? "Your file is ready" : "Download in progress"}</h2>
              </div>
              {!error && job && <span className="strategy-pill">{strategyLabel}</span>}
            </div>

            {error && <p className="error-message">{error}</p>}

            <div className="stats-grid">
              <div className="stat-card">
                <span>Downloaded so far</span>
                <strong>{formatBytes(job?.downloaded || 0)}{job?.total ? ` / ${formatBytes(job.total)}` : ""}</strong>
              </div>
              <div className="stat-card">
                <span>Average speed</span>
                <strong>{formatSpeed(job?.speed_bytes_per_second || 0)}</strong>
              </div>
              <div className="stat-card">
                <span>Time so far</span>
                <strong>{formatDuration(job?.elapsed_seconds || 0)}</strong>
              </div>
              <div className="stat-card">
                <span>Connections used</span>
                <strong>{job?.connections || "-"}</strong>
              </div>
            </div>

            <div className="section-title-row">
              <h3>What the downloader is doing</h3>
              <span>{error ? "Paused here" : job?.state === "complete" ? "All done" : "In progress"}</span>
            </div>
            <ol className="steps-list">
              {STEPS.map((step) => (
                <StepRow key={step.id} step={step} stage={stage} job={statusJob} failedAt={failedAt} />
              ))}
            </ol>

            {parts.length > 0 && (
              <div className="parts-section">
                <div className="section-title-row">
                  <h3>{job?.strategy === "parallel" ? "Download parts" : "File connection"}</h3>
                  {job?.strategy === "parallel" && <span>These parts are downloading together</span>}
                </div>
                <div className="parts-grid">
                  {parts.map((part) => <PartCard key={part.number} part={part} />)}
                </div>
              </div>
            )}

            {job?.stage === "assembling" && job.assembly_total > 0 && (
              <div className="assembly-progress">
                <div className="section-title-row">
                  <h3>Putting the parts together</h3>
                  <span>{Math.floor((job.assembly_downloaded / job.assembly_total) * 100)}%</span>
                </div>
                <progress
                  max={job.assembly_total}
                  value={job.assembly_downloaded}
                  aria-label="Assembling file progress"
                />
              </div>
            )}
          </section>
        )}

        <footer className="page-footer">
          Large files are saved on disk while they download, so the whole file does not need to fit in memory.
        </footer>
      </section>
    </main>
  );
}
