import { useEffect, useState } from "react";

// Career Companion. Left panel: Profile, Jobs & Roles, Settings; Resume (Session 11) and
// Interview (Session 12) are shown but not open yet.
// Session 9: build a profile from a pasted resume or six questions.
// Session 10: paste the job descriptions you found (saved, and embedded when you give a key),
// then match your profile against them in parallel: ranked roles, skill gaps, three first steps.
// Session 11: pick a saved JD, the LangGraph graph tailors your resume in a bounded loop, then pauses
// (interrupt) for you to approve, edit or reject. Unbacked claims block approval.
// Session 12: a five-question mock interview with a scorecard; a banner with the supervisor's next
// best step; memory across sessions (the Store); Export and Import in Settings.
// Your session is kept by the Postgres checkpointer: this tab remembers its id and picks it back up.
// Your OpenRouter or Anthropic key stays in this browser tab's sessionStorage and is sent only with your requests. When the chosen
// model needs a key and none is set, a prompt at the top of the page asks for it (or offers Offline demo).

const SECTIONS = [
  { id: "profile", label: "Profile" },
  { id: "jobs", label: "Jobs & Roles" },
  { id: "resume", label: "Resume" },
  { id: "stories", label: "STAR stories" },
  { id: "interview", label: "Interview" },
  { id: "settings", label: "Settings" },
];
const THREAD_KEY = "career-companion-thread";

// API keys live in the browser tab's sessionStorage: they survive a refresh or a code reload, and the
// browser deletes them when the tab is closed. Never localStorage (that outlives the tab), never a file,
// never the server's database. Each request sends the key along and the server forgets it afterwards.
// Default coaching model for each kind of key: Claude on an Anthropic key, the cheap Gemini 3.5 Flash Lite on an OpenRouter key.
const ANTHROPIC_DEFAULT = "claude-opus-5-5";
const OPENROUTER_DEFAULT = "google/gemini-3.5-flash-lite"; // cheap default for an OpenRouter key
const EMBEDDING_MODEL = "openai/text-embedding-3-small"; // Meaning match, always via OpenRouter (backend jobs.py)

// The model to switch to when the key changes, or "" to keep the current one.
function modelForKey(key, current) {
  const k = key.trim();
  const claude = current.startsWith("claude-") || current.startsWith("anthropic/claude-");
  if (k.startsWith("sk-ant-") && !claude) return ANTHROPIC_DEFAULT;
  if (k.startsWith("sk-or-") && current.startsWith("claude-")) return OPENROUTER_DEFAULT; // direct Claude ids need an Anthropic key
  return "";
}

const KEY_STORE = { main: "career-companion-api-key", meaning: "career-companion-meaning-key" };

function tabGet(name) {
  try {
    return sessionStorage.getItem(name) || "";
  } catch {
    return ""; // storage blocked: the key still works until the page reloads
  }
}

function tabSet(name, value) {
  try {
    if (value) sessionStorage.setItem(name, value);
    else sessionStorage.removeItem(name);
  } catch {
    /* storage blocked: keep it in memory only */
  }
}

function remember(id) {
  try {
    if (id) localStorage.setItem(THREAD_KEY, id);
    else localStorage.removeItem(THREAD_KEY);
  } catch {
    /* private window: the session still works until the tab closes */
  }
}

function recalled() {
  try {
    return localStorage.getItem(THREAD_KEY);
  } catch {
    return null;
  }
}

// "4 model calls · 12,345 tokens · $0.012": what the last run used, shown under its results.
function UsageLine({ run }) {
  if (!run) return null;
  return (
    <p className="coach-usage">
      <small>
        Last run: {run.calls} model call{run.calls === 1 ? "" : "s"} · {run.tokens.toLocaleString()} tokens · {money(run.cost_usd)}
        {run.models?.length > 0 && <> · {run.models.join(", ")}</>}
      </small>
    </p>
  );
}

function money(usd) {
  if (!usd) return "$0";
  return usd < 0.01 ? `$${usd.toFixed(5)}` : `$${usd.toFixed(3)}`;
}

export default function Coach() {
  const [section, setSection] = useState("profile");
  const [models, setModels] = useState([]);
  const [model, setModel] = useState("offline");
  const [custom, setCustom] = useState("");
  const [apiKey, setApiKey] = useState(() => tabGet(KEY_STORE.main));
  const [mode, setMode] = useState("resume");
  const [resume, setResume] = useState("");
  const [answer, setAnswer] = useState("");
  const [threadId, setThreadId] = useState(null);
  const [question, setQuestion] = useState("");
  const [profile, setProfile] = useState(null);
  const [retriever, setRetriever] = useState("lexical");
  const [roles, setRoles] = useState([]);
  const [plan, setPlan] = useState([]);
  const [jd, setJd] = useState("");
  const [jdLink, setJdLink] = useState(""); // optional web link for the pasted JD, kept in its text
  const [savedJobs, setSavedJobs] = useState([]);
  const [jobMsg, setJobMsg] = useState("");
  const [notes, setNotes] = useState([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [checkingKey, setCheckingKey] = useState(false);
  const [keyCheck, setKeyCheck] = useState(null);
  const [embedKey, setEmbedKey] = useState(() => tabGet(KEY_STORE.meaning)); // optional OpenRouter key, only for Meaning match embeddings
  const [embedCheck, setEmbedCheck] = useState(null);
  const [keyDraft, setKeyDraft] = useState(""); // what is typed in the key prompt, before "Use this key"
  const [lastRun, setLastRun] = useState(null);
  const [health, setHealth] = useState(null);
  const [resumeJobId, setResumeJobId] = useState("");
  const [review, setReview] = useState(null);
  const [resumeEdit, setResumeEdit] = useState("");
  const [approved, setApproved] = useState({});
  const [resumeMsg, setResumeMsg] = useState("");
  const [nextStep, setNextStep] = useState(null);
  const [scorecards, setScorecards] = useState({});
  const [interviewJobId, setInterviewJobId] = useState("");
  const [asking, setAsking] = useState(null);
  const [interviewAnswer, setInterviewAnswer] = useState("");
  const [scorecard, setScorecard] = useState(null);
  const [storyJobId, setStoryJobId] = useState("");
  const [storySets, setStorySets] = useState({}); // job_id -> {job, needs, stories, created}
  const [storyMsg, setStoryMsg] = useState("");
  const [dataMsg, setDataMsg] = useState("");

  const chosenModel = custom.trim() || model;
  const isClaude = (id) => id.startsWith("claude-") || id.startsWith("anthropic/claude-");
  const keyProvider = apiKey.trim().startsWith("sk-ant-") ? "Anthropic" : "OpenRouter";
  // Meaning match (embeddings) always needs an OpenRouter key: the dedicated one if given, else the main
  // key when that is an OpenRouter key. Everything else works with an OpenRouter or an Anthropic key.
  const isOpenRouterKey = (k) => k.trim().startsWith("sk-or-");
  const meaningKey = isOpenRouterKey(embedKey) ? embedKey.trim() : isOpenRouterKey(apiKey) ? apiKey.trim() : "";
  const meaningKeySource = isOpenRouterKey(embedKey) ? "the Meaning match key" : meaningKey ? "your main OpenRouter key" : "";
  const needsKey = chosenModel !== "offline";

  function apply(data) {
    setThreadId(data.thread_id);
    remember(data.thread_id);
    setQuestion(data.question || "");
    setProfile(data.profile && Object.keys(data.profile).length ? data.profile : null);
    setRoles(data.target_roles || []);
    setPlan(data.training_plan || []);
    setNotes(data.errors || []);
    if (data.usage) setLastRun({ ...data.usage, model: chosenModel });
    if (data.approved_resumes) setApproved(data.approved_resumes);
    if (data.scorecards) setScorecards(data.scorecards);
    if (data.next_step) setNextStep(data.next_step);
  }

  function applyInterview(data) {
    setAsking(data.asking);
    setScorecard(data.scorecard);
    setScorecards(data.scorecards || {});
    if (data.asking) setInterviewJobId(data.asking.job.job_id);
    if (data.next_step) setNextStep(data.next_step);
    if (data.usage) setLastRun({ ...data.usage, model: chosenModel });
  }

  function applyResume(data) {
    setReview(data.review);
    setResumeEdit(data.review ? data.review.draft : "");
    setApproved(data.approved_resumes || {});
    if (data.job) setResumeJobId(data.job.job_id);
    setResumeMsg(
      data.errors?.length ? data.errors.join(" ")
        : data.status === "approved" ? "Approved and saved."
        : data.status === "rejected" ? "Rejected: nothing was saved." : "",
    );
    if (data.usage) setLastRun({ ...data.usage, model: chosenModel });
  }

  function loadJobs() {
    fetch("/api/jobs").then((r) => r.json()).then((d) => setSavedJobs(d.jobs || [])).catch(() => {});
  }

  useEffect(() => tabSet(KEY_STORE.main, apiKey.trim()), [apiKey]);
  // A new kind of key picks its default model: Claude Opus 5.5 (Anthropic) or free Gemma 4 (OpenRouter).
  useEffect(() => {
    const next = modelForKey(apiKey, chosenModel);
    if (next) { setCustom(""); setModel(next); }
  }, [keyProvider, apiKey !== ""]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => tabSet(KEY_STORE.meaning, embedKey.trim()), [embedKey]);

  useEffect(() => {
    loadJobs();
    fetch("/api/models")
      .then((r) => r.json())
      .then((m) => { setModels(m.models); setModel(modelForKey(tabGet(KEY_STORE.main), m.default) || m.default); })
      .catch(() => setError("Backend not reachable."));
    fetch("/api/health").then((r) => r.json()).then(setHealth).catch(() => {});
    const saved = recalled();
    if (saved) {
      fetch(`/api/coach/state?thread_id=${encodeURIComponent(saved)}`)
        .then((r) => (r.ok ? r.json() : Promise.reject()))
        .then((data) => { apply(data); if (data.question) setMode("chat"); })
        .catch(() => remember(null));
      fetch(`/api/resume?thread_id=${encodeURIComponent(saved)}`)
        .then((r) => (r.ok ? r.json() : Promise.reject()))
        .then(applyResume)
        .catch(() => {});
      fetch(`/api/interview?thread_id=${encodeURIComponent(saved)}`)
        .then((r) => (r.ok ? r.json() : Promise.reject()))
        .then(applyInterview)
        .catch(() => {});
    } else {
      recallSession();
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function post(url, body) {
    setBusy(true);
    setError("");
    try {
      const r = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: chosenModel, api_key: apiKey, embed_key: embedKey, retriever, ...body }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || r.statusText);
      return data;
    } catch (e) {
      setError(String(e.message || e));
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function send(body) {
    const data = await post("/api/coach", { thread_id: threadId, ...body });
    if (data) apply(data);
  }

  async function matchAgain() {
    const data = await post("/api/coach/roles", { thread_id: threadId });
    if (data) apply(data);
  }

  async function recallSession() {
    // A new session that starts from what the Store remembers (Session 12).
    const r = await fetch("/api/coach/recall", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ retriever }) });
    if (r.ok) apply(await r.json());
  }

  async function startInterview() {
    const data = await post("/api/interview/start", { thread_id: threadId, job_id: interviewJobId });
    if (data) applyInterview(data);
  }

  async function sendAnswer() {
    const data = await post("/api/interview/answer", { thread_id: threadId, answer: interviewAnswer });
    if (data) { applyInterview(data); setInterviewAnswer(""); }
  }

  async function exportData() {
    const data = await (await fetch("/api/export")).json();
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `career-companion-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    setDataMsg("Exported. Keep the file private: it holds your resume and the jobs you saved.");
  }

  async function importData(file) {
    if (!file) return;
    try {
      const data = await post("/api/import", JSON.parse(await file.text()));
      if (!data) return;
      setDataMsg(`Imported: profile ${data.profile ? "yes" : "no"}, ${data.jobs} jobs, ${data.approved_resumes} resumes, ${data.scorecards} scorecards.`);
      loadJobs();
      startOver("resume");
      await recallSession();
    } catch {
      setDataMsg("That file is not a Career Companion export.");
    }
  }

  // STAR stories: brainstorming drafts for one job's 3 greatest needs.
  useEffect(() => {
    if (!threadId) return;
    fetch(`/api/stories?thread_id=${encodeURIComponent(threadId)}`)
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((data) => setStorySets(data.story_sets || {}))
      .catch(() => {});
  }, [threadId]);

  async function writeStories() {
    setStoryMsg("");
    const data = await post("/api/stories", { thread_id: threadId, job_id: storyJobId });
    if (!data) return;
    setStorySets(data.story_sets || {});
    if (data.usage) setLastRun({ ...data.usage, model: chosenModel });
    if (!data.story_set?.stories?.length) setStoryMsg("No needs found in that job description. Try another job, or a model instead of the Offline demo.");
  }

  function openStories(jobId) {
    setStoryJobId(jobId);
    setSection("stories");
  }

  function storyText(set) {
    const head = `STAR stories for ${set.job.title}${set.job.company ? `, ${set.job.company}` : ""}`;
    return [head, ...set.stories.map((st) => [
      `\nNeed ${st.rank}: ${st.need}`,
      `Situation: ${st.situation}`, `Task: ${st.task}`, `Action: ${st.action}`, `Result: ${st.result}`,
      `Resume line: ${st.resume_line}`,
    ].join("\n"))].join("\n");
  }

  async function startResume() {
    setResumeMsg("");
    const data = await post("/api/resume/start", { thread_id: threadId, job_id: resumeJobId });
    if (data) applyResume(data);
  }

  async function decide(action, extra = {}) {
    const data = await post("/api/resume/decide", { thread_id: threadId, action, ...extra });
    if (data) applyResume(data);
  }

  async function saveJd() {
    setJobMsg("");
    const link = jdLink.trim();
    const text = link && !jd.includes(link) ? `Link: ${link}\n\n${jd}` : jd;
    const data = await post("/api/jobs", { text });
    if (!data) return;
    setJobMsg(`Saved: ${data.title}${data.embedded ? " (embedded for Meaning match)" : (meaningKey ? " (not embedded: check the OpenRouter key)" : " (word match only: add an OpenRouter key for Meaning match to embed it)")}`);
    if (data.usage) setLastRun({ ...data.usage, model: chosenModel });
    setJd("");
    setJdLink("");
    loadJobs();
  }

  // Read one posting from its link (backend fetches that one page); the user checks it, then saves.
  async function readFromLink() {
    setBusy(true);
    setJobMsg("");
    setError("");
    try {
      const r = await fetch("/api/jobs/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: jdLink.trim() }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || r.statusText);
      setJd(data.text);
      setJobMsg("Read the posting. Check the text below (trim anything that is not the job), then press Save this job.");
    } catch (e) {
      setJobMsg(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  function goAddJob() {
    setSection("jobs");
    setTimeout(() => {
      document.getElementById("add-job")?.scrollIntoView({ behavior: "smooth", block: "center" });
      document.getElementById("jd-link")?.focus();
    }, 0);
  }

  async function deleteJd(id) {
    await fetch(`/api/jobs/${id}`, { method: "DELETE" });
    loadJobs();
  }

  async function testApiKey(key = apiKey, setResult = setKeyCheck) {
    setCheckingKey(true);
    setResult(null);
    try {
      const r = await fetch("/api/coach/test-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: key }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || r.statusText);
      setResult({ ok: true, message: "API key is valid." });
    } catch (e) {
      setResult({ ok: false, message: String(e.message || e) });
    } finally {
      setCheckingKey(false);
    }
  }

  // The key prompt: the key is kept in this tab's sessionStorage (see KEY_STORE): it survives a refresh,
  // and is gone when the tab closes. Nothing is written to disk or to the server.
  function applyKey(e) {
    e.preventDefault();
    const key = keyDraft.trim();
    if (!key) return;
    setApiKey(key);
    setKeyDraft("");
    // An Anthropic key only reaches Claude: switch to a direct Claude model if another is selected.
    testApiKey(key);
  }

  function chooseOffline() {
    setCustom("");
    setModel("offline");
  }

  function startOver(next) {
    setMode(next);
    setThreadId(null);
    remember(null);
    setQuestion("");
    setProfile(null);
    setRoles([]);
    setPlan([]);
    setNotes([]);
    setReview(null);
    setApproved({});
    setAsking(null);
    setScorecard(null);
    setError("");
  }

  return (
    <div className="coach">
      <aside className="coach-nav">
        <a href="/" className="coach-home">← Home</a>
        <p className="coach-brand">Career Companion</p>
        <nav aria-label="Career Companion sections">
          {SECTIONS.map((s) => (
            <button
              key={s.id}
              className={`coach-tab${section === s.id ? " is-active" : ""}`}
              aria-current={section === s.id ? "page" : undefined}
              aria-label={s.soon ? `${s.label}, coming in ${s.soon}` : s.label}
              disabled={Boolean(s.soon)}
              onClick={() => setSection(s.id)}
            >
              <span>{s.label}</span>
              {s.soon && <small>{s.soon}</small>}
            </button>
          ))}
        </nav>
        <p className="coach-meta">
          Coaching model: <strong>{(models.find((m) => m.id === chosenModel) || {}).label || chosenModel}</strong>
          {chosenModel !== "offline" && <><br /><small>{chosenModel} · via {chosenModel.startsWith("claude-") ? "Anthropic" : "OpenRouter"}{chosenModel.endsWith(":free") ? " · free, rate-limited" : ""}</small></>}
          <br />Meaning match model: <small>{EMBEDDING_MODEL} · via OpenRouter</small>
          <br />API key: {!needsKey ? "not needed (offline)" : apiKey ? (
            <>
              {checkingKey ? "checking…" : keyCheck && !keyCheck.ok ? <span className="coach-error">not valid</span> : <span className="coach-ok">{keyProvider} key set for this tab</span>}
              {" "}<button type="button" className="coach-link" onClick={() => setSection("settings")}>Change</button>
            </>
          ) : <span className="coach-error">needed</span>}
          <br />Meaning match: {meaningKey ? <span className="coach-ok">OpenRouter key set</span> : <button type="button" className="coach-link" onClick={() => setSection("settings")}>needs an OpenRouter key</button>}
          {health && <><br />Saved in: {health.checkpointer === "postgres" ? "Postgres" : "memory (lost on restart)"}</>}
        </p>
      </aside>

      <main className="coach-main">
        {needsKey && !apiKey && (
          <form className="coach-keybox" onSubmit={applyKey}>
            <p><strong>Enter your OpenRouter or Anthropic API key</strong> to use <strong>{chosenModel}</strong>.</p>
            <div className="coach-keyrow">
              <input className="coach-input" type="password" autoComplete="off" placeholder="sk-or-… or sk-ant-…" value={keyDraft} onChange={(e) => setKeyDraft(e.target.value)} aria-label="OpenRouter or Anthropic API key" />
              <button type="submit" disabled={!keyDraft.trim()}>Use this key</button>
              <button type="button" className="coach-quiet" onClick={chooseOffline}>Use Offline demo instead</button>
            </div>
            <small>
              Kept in this browser tab only (it survives a refresh, and is erased when you close the tab) and sent only with your requests.
              An <a href="https://openrouter.ai/keys" target="_blank" rel="noreferrer">OpenRouter key</a> (sk-or-…) reaches any
              model; an <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noreferrer">Anthropic key</a> (sk-ant-…)
              calls Claude directly and switches you to a Claude model. A claude.ai subscription is not an API key. Set a
              spending limit on either account. Offline demo is free and private, with sample answers.
            </small>
          </form>
        )}
        {needsKey && apiKey && keyCheck && !keyCheck.ok && (
          <p className="coach-error" role="alert">API key check failed: {keyCheck.message} <button type="button" className="coach-link" onClick={() => { setApiKey(""); setKeyCheck(null); }}>Enter it again</button></p>
        )}
        {nextStep && (
          <div className="coach-banner" role="status">
            <span><strong>Next:</strong> {nextStep.text}</span>
            {nextStep.section !== section && <button className="coach-quiet" onClick={() => setSection(nextStep.section)}>Go</button>}
          </div>
        )}
        {busy && <p className="coach-busy" role="status">Working…</p>}
        {error && <p className="coach-error" role="alert">{error}</p>}

        {section === "profile" && (
          <section>
            <h1>Tell me about you</h1>
            <p className="intro">Paste your resume, or answer six questions. Both end in the same profile.</p>
            <p>
              <button disabled={mode === "resume"} onClick={() => startOver("resume")}>Paste a resume</button>{" "}
              <button disabled={mode === "chat"} onClick={() => { startOver("chat"); send({}); }}>Answer questions</button>
            </p>
            {mode === "resume" && (
              <>
                <textarea rows={10} value={resume} onChange={(e) => setResume(e.target.value)} placeholder="Paste your resume text" />
                <button disabled={busy || !resume.trim()} onClick={() => send({ resume_text: resume })}>Build my profile</button>
              </>
            )}
            {mode === "chat" && question && (
              <>
                <p><strong>{question}</strong></p>
                <input className="coach-input" value={answer} onChange={(e) => setAnswer(e.target.value)} onKeyDown={(e) => e.key === "Enter" && answer && (send({ answer }), setAnswer(""))} />
                <button disabled={busy || !answer} onClick={() => { send({ answer }); setAnswer(""); }}>Send</button>
              </>
            )}
            {profile && (
              <div className="coach-card">
                <h2>Your profile</h2>
                <p><strong>{profile.name}</strong>{profile.current_role ? `, ${profile.current_role}` : ""}{profile.years_experience ? `, ${profile.years_experience} years` : ""}</p>
                <p>Dream role: <strong>{profile.target_role || "not given"}</strong></p>
                <p>Skills: {profile.skills.map((s) => s.name).join(", ") || "none yet"}</p>
                <p>Interests: {profile.interests.join(", ") || "none yet"}</p>
                <button onClick={() => setSection("jobs")}>See roles that fit →</button>
              </div>
            )}
            {profile && <UsageLine run={lastRun} />}
          </section>
        )}

        {section === "jobs" && (
          <section>
            <h1>Jobs & Roles</h1>
            <p className="intro">
              Add the jobs you found: paste the posting's link and press <strong>Read from link</strong>, or paste the
              description itself. Check the text, then save. One page at a time, only when you ask: no crawling.
            </p>
            <p className="coach-usage">
              Some sites, such as LinkedIn, Indeed and Glassdoor, ask for a sign-in before they show a job to a server, so
              Read from link can fail on the online site even when the link opens in your browser. Then copy the job text
              from your browser and paste it below, or use the company's own careers page link ("Apply on company website").
            </p>
            <div className="coach-keyrow" id="add-job">
              <input id="jd-link" className="coach-input" type="url" value={jdLink} onChange={(e) => setJdLink(e.target.value)} placeholder="Job link: https://…" aria-label="Job link" />
              <button type="button" disabled={busy || !/^https?:\/\//.test(jdLink.trim())} onClick={readFromLink}>Read from link</button>
            </div>
            <textarea rows={8} value={jd} onChange={(e) => setJd(e.target.value)} placeholder="…or paste the job description: the title, company and the whole text" />
            <button disabled={busy || jd.trim().length < 40} onClick={saveJd}>Save this job</button>
            {jobMsg && <p role="status">{jobMsg}</p>}
            <h2>Saved jobs</h2>
            {savedJobs.length > 0 ? (
              <ul className="coach-list">
                {savedJobs.map((j) => (
                  <li key={j.job_id}>
                    <span><strong>{j.url ? <a href={j.url} target="_blank" rel="noreferrer">{j.title}</a> : j.title}</strong>{j.company ? `, ${j.company}` : ""}<br /><small>{j.skills.join(", ") || "no skills found"}{j.embedded ? "" : " · not embedded"}</small></span>
                    <span>
                      <button className="coach-quiet" disabled={!profile} onClick={() => openStories(j.job_id)} title={profile ? "" : "Build your profile first"}>STAR stories</button>
                      <button className="coach-quiet" onClick={() => deleteJd(j.job_id)} aria-label={`Delete ${j.title}`}>Delete</button>
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p><small>None yet: matching uses eight fictional demo postings until you save one.</small></p>
            )}
            <fieldset className="coach-field">
              <legend>Search with</legend>
              <label><input type="radio" name="retriever" checked={retriever === "lexical"} onChange={() => setRetriever("lexical")} /> Word match (offline, free)</label>
              <label><input type="radio" name="retriever" checked={retriever === "pgvector"} onChange={() => setRetriever("pgvector")} /> Meaning match (pgvector: needs an OpenRouter key, and jobs saved with it)</label>
              {retriever === "pgvector" && (meaningKey ? (
                <p><small className="coach-ok">Using {meaningKeySource} for Meaning match.</small></p>
              ) : (
                <div className="coach-keyrow">
                  <input className="coach-input" type="password" autoComplete="off" placeholder="OpenRouter key for Meaning match: sk-or-…" value={embedKey} onChange={(e) => { setEmbedKey(e.target.value); setEmbedCheck(null); }} aria-label="OpenRouter key for Meaning match" />
                  {embedKey.trim() && !isOpenRouterKey(embedKey) && <small className="coach-error">Meaning match needs an OpenRouter key (sk-or-…).</small>}
                </div>
              ))}
            </fieldset>
            <button disabled={busy || !profile || (retriever === "pgvector" && !meaningKey)} onClick={matchAgain}>{profile ? "Match my profile" : "Build your profile first"}</button>
            {notes.length > 0 && <p className="coach-note">{notes.join(" ")}</p>}
            {roles.length > 0 && (
              <>
                <h2>Roles that fit you</h2>
                {roles.some((r) => !r.job_id.startsWith("jd-")) && (
                  <p className="coach-note">
                    These include fictional demo postings, used until you save real jobs.{" "}
                    <button type="button" className="coach-link" onClick={goAddJob}>Add a real job</button> (a link or the text), then press Match my profile again.
                  </p>
                )}
                <div className="coach-table">
                  <table>
                    <thead><tr><th>Role</th><th>Match</th><th>You have</th><th>To learn</th><th>Link</th></tr></thead>
                    <tbody>
                      {roles.map((r) => (
                        <tr key={r.job_id}>
                          <td><strong>{r.title}</strong><br /><small>{r.company}</small></td>
                          <td>{Math.round(r.match_score * 100)}%</td>
                          <td>{r.matched_skills.join(", ") || "—"}</td>
                          <td>{r.missing_skills.join(", ") || "Nothing: apply!"}</td>
                          <td>{r.url ? <a href={r.url} target="_blank" rel="noreferrer">Open job ↗</a> : (r.job_id.startsWith("jd-")
                            ? <small>no link saved</small>
                            : <button type="button" className="coach-link" onClick={goAddJob}>Demo: add a real job ↑</button>)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
            {roles.length > 0 && <UsageLine run={lastRun} />}
            {plan.length > 0 && (
              <>
                <h2>Your next three steps</h2>
                <ol>
                  {plan.map((p) => <li key={p.skill}><strong>{p.skill}</strong>: {p.first_step} <small>({p.why})</small></li>)}
                </ol>
              </>
            )}
          </section>
        )}

        {section === "stories" && (
          <section>
            <h1>STAR stories</h1>
            <p className="intro">
              Pick a job. The coach finds its <strong>3 greatest needs</strong> and drafts, for each one, a STAR story
              (Situation, Task, Action, Result) and a resume line that would answer it. They are brainstorming drafts:
              they may go beyond your profile to remind you of work you forgot to mention. Fill in every [bracket] with
              your real details, and keep only what is true.
            </p>
            {!profile ? (
              <p>Build your profile first.</p>
            ) : (
              <>
                <select className="coach-input" value={storyJobId} onChange={(e) => setStoryJobId(e.target.value)}>
                  <option value="">Choose a job…</option>
                  {[...savedJobs, ...roles.filter((r) => !savedJobs.some((j) => j.job_id === r.job_id))].map((j) => (
                    <option key={j.job_id} value={j.job_id}>{j.title}{j.company ? `, ${j.company}` : ""}{storySets[j.job_id] ? " ✓" : ""}</option>
                  ))}
                </select>
                <button disabled={busy || !storyJobId} onClick={writeStories}>{storySets[storyJobId] ? "Write new drafts" : "Write 3 STAR stories"}</button>
                {chosenModel === "offline" && <p><small>Offline demo: fixed templates from the posting's top skills. Use a model for real drafts.</small></p>}
              </>
            )}
            {storyMsg && <p role="status" className="coach-note">{storyMsg}</p>}
            {storySets[storyJobId] && (() => {
              const set = storySets[storyJobId];
              return (
                <>
                  <h2>
                    {set.job.url ? <a href={set.job.url} target="_blank" rel="noreferrer">{set.job.title}</a> : set.job.title}
                    {set.job.company ? `, ${set.job.company}` : ""}{" "}
                    <button className="coach-quiet" onClick={() => navigator.clipboard?.writeText(storyText(set))}>Copy all</button>
                  </h2>
                  {set.stories.map((st) => (
                    <div className="coach-card" key={st.rank}>
                      <h3>Need {st.rank}: {st.need}</h3>
                      {st.why && <p><small>{st.why}</small></p>}
                      <dl className="coach-star">
                        <dt>Situation</dt><dd>{st.situation}</dd>
                        <dt>Task</dt><dd>{st.task}</dd>
                        <dt>Action</dt><dd>{st.action}</dd>
                        <dt>Result</dt><dd>{st.result}</dd>
                      </dl>
                      <p>
                        <strong>Resume line:</strong> {st.resume_line}{" "}
                        <button className="coach-quiet" onClick={() => navigator.clipboard?.writeText(st.resume_line)}>Copy</button>
                      </p>
                      {st.recall && <p><small><strong>To remember a real example:</strong> {st.recall}</small></p>}
                      {st.where && <p><small><strong>Might come from:</strong> {st.where}</small></p>}
                      {st.new_skills?.length > 0 && (
                        <p className="coach-note"><small>Not in your profile yet: {st.new_skills.join(", ")}. Add it to your profile if it is true for you.</small></p>
                      )}
                    </div>
                  ))}
                  <UsageLine run={lastRun} />
                </>
              );
            })()}
          </section>
        )}

        {section === "resume" && (
          <section>
            <h1>Resume</h1>
            <p className="intro">Pick a job you saved. Your resume is tailored to it, scored, and revised at most three times, then it waits for you. Nothing is saved until you approve.</p>
            {!profile ? (
              <p>Build your profile first.</p>
            ) : (
              <>
                <select className="coach-input" value={resumeJobId} onChange={(e) => setResumeJobId(e.target.value)}>
                  <option value="">Choose a job…</option>
                  {[...roles, ...savedJobs.filter((j) => !roles.some((r) => r.job_id === j.job_id))].map((j) => (
                    <option key={j.job_id} value={j.job_id}>{j.title}{j.company ? `, ${j.company}` : ""}{approved[j.job_id] ? " ✓" : ""}</option>
                  ))}
                </select>
                <button disabled={busy || !resumeJobId} onClick={startResume}>{review ? "Start again for this job" : "Tailor my resume"}</button>
              </>
            )}
            {resumeMsg && <p role="status" className="coach-note">{resumeMsg}</p>}
            {review && (
              <div className="coach-card">
                <h2>Waiting for you · {review.job.title}</h2>
                <p>
                  Keyword coverage: <strong>{review.coverage}%</strong> (goal 85%) after {review.rounds.length} round{review.rounds.length === 1 ? "" : "s"}
                  {review.missing.length > 0 && <><br /><small>Still missing: {review.missing.join(", ")}</small></>}
                </p>
                <ol className="coach-rounds">
                  {review.rounds.map((r) => <li key={r.round}>Round {r.round}: {r.coverage}%{r.flags ? `, ${r.flags} flag${r.flags === 1 ? "" : "s"}` : ""}</li>)}
                </ol>
                {review.fact_flags.length > 0 && (
                  <div className="coach-flags" role="alert">
                    <strong>Not backed by your profile: approval is blocked.</strong>
                    <ul>{review.fact_flags.map((f) => <li key={f}>{f}</li>)}</ul>
                    <small>Edit these out below, or add the skill to your profile only if you truly have it.</small>
                  </div>
                )}
                <h2>What changed</h2>
                <pre className="coach-diff">
                  {review.draft.split("\n").map((line, i) => (
                    <span key={i} className={review.original.split("\n").includes(line) ? "" : "is-added"}>{line || " "}{"\n"}</span>
                  ))}
                </pre>
                <h2>Edit before you approve</h2>
                <textarea rows={10} value={resumeEdit} onChange={(e) => setResumeEdit(e.target.value)} />
                <p className="coach-actions">
                  <button disabled={busy || review.fact_flags.length > 0 || resumeEdit !== review.draft} onClick={() => decide("approve")}>Approve</button>
                  <button disabled={busy || resumeEdit === review.draft} onClick={() => decide("edit", { text: resumeEdit, approve: true })}>Save my edit and approve</button>
                  <button className="coach-quiet" disabled={busy || resumeEdit === review.draft} onClick={() => decide("edit", { text: resumeEdit })}>Check my edit</button>
                  <button className="coach-quiet" disabled={busy} onClick={() => decide("reject")}>Reject</button>
                </p>
              </div>
            )}
            {Object.keys(approved).length > 0 && (
              <>
                <h2>Approved resumes</h2>
                {Object.values(approved).map((a) => (
                  <details key={a.job_id} className="coach-card">
                    <summary><strong>{a.title}</strong>{a.company ? `, ${a.company}` : ""} · {a.coverage}% · {a.approved_at.slice(0, 10)}</summary>
                    <pre className="coach-diff">{a.text}</pre>
                    <button className="coach-quiet" onClick={() => navigator.clipboard?.writeText(a.text)}>Copy</button>
                  </details>
                ))}
              </>
            )}
          </section>
        )}

        {section === "interview" && (
          <section>
            <h1>Interview</h1>
            <p className="intro">Five questions for a job you saved. The next question gets harder after a strong answer, and easier after a weak one. Then a scorecard.</p>
            {!profile ? (
              <p>Build your profile first.</p>
            ) : !asking && (
              <>
                <select className="coach-input" value={interviewJobId} onChange={(e) => setInterviewJobId(e.target.value)}>
                  <option value="">Choose a job…</option>
                  {[...roles, ...savedJobs.filter((j) => !roles.some((r) => r.job_id === j.job_id))].map((j) => (
                    <option key={j.job_id} value={j.job_id}>{j.title}{j.company ? `, ${j.company}` : ""}{scorecards[j.job_id] ? ` · last ${scorecards[j.job_id].average}/5` : ""}</option>
                  ))}
                </select>
                <button disabled={busy || !interviewJobId} onClick={startInterview}>Start the interview</button>
              </>
            )}
            {asking && (
              <div className="coach-card">
                <h2>Question {asking.question.number} of {asking.of} · {({ 1: "warm-up", 2: "standard", 3: "stretch" })[asking.question.level]}</h2>
                <p className="coach-question">{asking.question.text}</p>
                <textarea rows={6} value={interviewAnswer} onChange={(e) => setInterviewAnswer(e.target.value)} placeholder="Answer as you would out loud: what you did, how, and the result." />
                <button disabled={busy || !interviewAnswer.trim()} onClick={sendAnswer}>Send my answer</button>
              </div>
            )}
            {scorecard && !asking && (
              <div className="coach-card">
                <h2>Scorecard · {scorecard.title}</h2>
                <p className="coach-score"><strong>{scorecard.average}</strong> / 5</p>
                <ol>
                  {scorecard.questions.map((q) => <li key={q.number}>{q.question} <strong>{q.score}/5</strong></li>)}
                </ol>
                {scorecard.strengths.length > 0 && <p><strong>Went well:</strong> {scorecard.strengths.join("; ")}</p>}
                {scorecard.practise.length > 0 && <p><strong>Practise:</strong> {scorecard.practise.join("; ")}</p>}
              </div>
            )}
          </section>
        )}

        {section === "settings" && (
          <section>
            <h1>Settings</h1>
            <fieldset className="coach-field">
              <legend>Model</legend>
              <select value={model} onChange={(e) => setModel(e.target.value)}>
                {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
              <input className="coach-input" placeholder="or a custom model id (OpenRouter id, or claude-… with an Anthropic key)" value={custom} onChange={(e) => setCustom(e.target.value)} />
              <small>The list comes from backend/config/models.yaml.</small>
            </fieldset>
            <p className="coach-privacy">
              <strong>Privacy:</strong> your resume, answers and job descriptions are sent to the model you pick, through
              OpenRouter or, with an Anthropic key, straight to Anthropic. <strong>Offline demo</strong> is the private option: nothing leaves this computer.
            </p>
            {needsKey && (
              <fieldset className="coach-field">
                <legend>API key (OpenRouter or Anthropic)</legend>
                <input className="coach-input" type="password" autoComplete="off" placeholder="sk-or-… or sk-ant-…" value={apiKey} onChange={(e) => { setApiKey(e.target.value); setKeyCheck(null); }} />
                <button type="button" disabled={checkingKey || busy || !apiKey.trim()} onClick={() => testApiKey()}>{checkingKey ? "Checking key…" : "Test API key"}</button>
                {keyCheck && <p role={keyCheck.ok ? "status" : "alert"} className={keyCheck.ok ? "coach-ok" : "coach-error"}>{keyCheck.message}</p>}
                {apiKey.trim().startsWith("sk-ant-") && !isClaude(chosenModel) && (
                  <p className="coach-error" role="alert">An Anthropic key only works with Claude models: pick one of the "Anthropic key" models above.</p>
                )}
                <small>Your key stays in this browser tab until you close it, is sent only with your requests, and is never saved on the server. Meaning match (embeddings) needs an OpenRouter key.</small>
                {(apiKey || embedKey) && <p><button type="button" className="coach-quiet" onClick={() => { setApiKey(""); setEmbedKey(""); setKeyCheck(null); setEmbedCheck(null); }}>Forget my keys now</button></p>}
              </fieldset>
            )}
            {(
              <fieldset className="coach-field">
                <legend>OpenRouter key for Meaning match</legend>
                <p><small>
                  Meaning match always needs an OpenRouter key; everything else works with the main key above (OpenRouter or
                  Anthropic). Leave this empty to reuse your main key when it is an OpenRouter key. This key is used only to embed job descriptions and your profile, with the cheapest embedding model,
                  <code>openai/text-embedding-3-small</code> (about $0.02 per million tokens). No OpenRouter chat model is used.
                </small></p>
                <input className="coach-input" type="password" autoComplete="off" placeholder="sk-or-…" value={embedKey} onChange={(e) => { setEmbedKey(e.target.value); setEmbedCheck(null); }} aria-label="OpenRouter key for Meaning match" />
                <button type="button" disabled={checkingKey || busy || !embedKey.trim()} onClick={() => testApiKey(embedKey, setEmbedCheck)}>{checkingKey ? "Checking key…" : "Test this key"}</button>
                {embedKey.trim().startsWith("sk-ant-") && <p className="coach-error" role="alert">This box needs an OpenRouter key (sk-or-…), not an Anthropic key.</p>}
                {embedCheck && <p role={embedCheck.ok ? "status" : "alert"} className={embedCheck.ok ? "coach-ok" : "coach-error"}>{embedCheck.message}</p>}
                <p><small>{meaningKey ? `Meaning match will use ${meaningKeySource}.` : "No OpenRouter key yet: Meaning match is off, Word match still works."}</small></p>
                <small>Kept in this browser tab until you close it, like your main key. Save jobs after adding it so they get embedded.</small>
              </fieldset>
            )}
            <fieldset className="coach-field">
              <legend>Cost of the last run</legend>
              {lastRun ? (
                <p>
                  {lastRun.calls} call{lastRun.calls === 1 ? "" : "s"} · {lastRun.tokens.toLocaleString()} tokens · <strong>{money(lastRun.cost_usd)}</strong>
                  {lastRun.models.length > 0 && <><br /><small>{lastRun.models.join(", ")}</small></>}
                </p>
              ) : (
                <p><small>Nothing run yet.</small></p>
              )}
              <small>Tokens × the model's price, as OpenRouter reports it (Anthropic list prices for direct Claude). Offline demo always costs $0.</small>
            </fieldset>
            <fieldset className="coach-field">
              <legend>Your data</legend>
              <p><small>Export your profile, saved jobs, approved resumes and scorecards to one file. Import it into a new clone, or another computer, to carry on.</small></p>
              <p className="coach-actions">
                <button className="coach-quiet" onClick={exportData}>Export</button>
                <label className="coach-quiet coach-file">Import<input type="file" accept="application/json" onChange={(e) => importData(e.target.files[0])} /></label>
              </p>
              {dataMsg && <p role="status"><small>{dataMsg}</small></p>}
            </fieldset>
            <fieldset className="coach-field">
              <legend>Your session</legend>
              <p><small>{threadId ? `Saved as ${threadId.slice(0, 8)}…` : "No session yet."}</small></p>
              <button className="coach-quiet" disabled={!threadId} onClick={() => { startOver("resume"); setSection("profile"); }}>Start a new session</button>
              <small>Your profile, approved resumes and scorecards stay remembered; a new session picks them up.</small>
            </fieldset>
          </section>
        )}
      </main>
    </div>
  );
}
