import "./About.css";

const FLOW_STEPS = [
  { number: "1", title: "Paste a link", text: "You give the app a direct file URL." },
  { number: "2", title: "Check the server", text: "The backend tests whether byte ranges work." },
  { number: "3", title: "Download parts", text: "Up to four requests fetch different ranges." },
  { number: "4", title: "Put them together", text: "The backend joins the parts in order." },
  { number: "5", title: "Save the file", text: "The finished file goes to your browser." },
];

export default function About() {
  return (
    <main className="page-shell about-shell">
      <article className="downloader-card about-card" aria-labelledby="about-title">
        <header className="page-header about-header">
          <div className="page-header-copy">
            <div className="eyebrow">ABOUT THIS PROJECT</div>
            <h1 id="about-title">About the downloader</h1>
            <p className="intro">What happens to your file after you paste a link.</p>
          </div>
          <a className="about-link" href="/">Back to downloader</a>
        </header>

        <div className="about-content">
          <section className="about-section">
            <h2>What the app does</h2>
            <p>
              Paste a direct link to a publicly available file. The backend checks whether the
              server supports byte ranges. If it does, the file is downloaded in up to four parts
              at once and joined. If it does not, the backend downloads it over one connection.
            </p>
            <p>
              While the download runs, the page shows the current step, bytes received, average
              speed, elapsed time, number of connections, and progress for each part.
            </p>
          </section>

          <section className="about-section">
            <h2>How parts are downloaded</h2>
            <p>
              A file is a long sequence of bytes. A range request asks for just one section of it.
              For example, the backend can request bytes 0 through 999, then bytes 1000 through
              1999, while another connection requests the next section.
            </p>

            <div className="range-example" aria-label="A file divided into byte ranges">
              <div className="range-file-label">One file, split into ranges</div>
              <div className="range-blocks">
                <div><strong>Part 1</strong><code>bytes 0-999</code></div>
                <div><strong>Part 2</strong><code>bytes 1000-1999</code></div>
                <div><strong>Part 3</strong><code>bytes 2000-2999</code></div>
                <div><strong>Part 4</strong><code>bytes 3000-3999</code></div>
              </div>
              <p>These example ranges cover a 4,000-byte file. Real ranges are sized to fit the file.</p>
            </div>

            <ol className="about-flow" aria-label="Download flow">
              {FLOW_STEPS.map((step) => (
                <li key={step.number}>
                  <span className="flow-number">{step.number}</span>
                  <strong>{step.title}</strong>
                  <p>{step.text}</p>
                </li>
              ))}
            </ol>

            <p>
              The app downloads over several network connections. Python worker threads manage the
              blocking requests; extra CPU cores are not what makes the download faster. Whether
              parallel requests help depends on your connection and how the remote server handles
              them. Some servers may be no faster, or may even be slower, with several requests.
            </p>
          </section>

          <section className="about-section">
            <h2>What it is built with</h2>
            <div className="about-cards">
              <div className="about-info-card">
                <h3>Frontend</h3>
                <p>React and React DOM render the page and update its progress display.</p>
                <p>Vite and its React plugin serve the page during development and build the files used by FastAPI.</p>
              </div>
              <div className="about-info-card">
                <h3>Backend</h3>
                <p>FastAPI handles API requests, and Uvicorn runs the Python web app.</p>
                <p>Python's standard library handles HTTP connections, worker threads, and temporary files.</p>
              </div>
            </div>
          </section>

          <section className="about-section">
            <h2>Limits and file handling</h2>
            <ul className="about-list">
              <li>Links that require sign-in, cookies, or a browser session may not work. Use a direct file link.</li>
              <li>Parallel downloading requires byte-range support. Without it, the app uses one connection.</li>
              <li>Private and local network addresses are blocked. The same check is applied to redirect destinations.</li>
              <li>The backend writes temporary parts and the assembled file to the machine's system temporary folder. It removes that folder after a failed download or after the browser response finishes.</li>
              <li>Job status lives in the FastAPI process memory, not a database. Restarting FastAPI clears active jobs.</li>
            </ul>
            <p className="privacy-note">
              The file passes through the machine running FastAPI. If you run the app on a hosted
              server, that server handles the file data. This project only describes its own
              temporary-file cleanup; it cannot speak for the host's backups or monitoring.
            </p>
          </section>

          <div className="about-bottom-link">
            <a className="back-button" href="/">Back to the downloader</a>
          </div>
        </div>
      </article>
    </main>
  );
}
