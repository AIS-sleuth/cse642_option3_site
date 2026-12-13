import { useEffect, useState } from "react";
import { authMessage, loadAuth } from "./auth.js";

// Shows the sign-in screen before Career Companion when the server has sign-in on, and passes the
// signed-in account to the page. With sign-in off (local development) it shows the page straight away.
export function AuthGate({ children }) {
  const [state, setState] = useState({ loading: true, fb: null, user: null });

  useEffect(() => {
    let stop = () => {};
    loadAuth()
      .then((fb) => {
        if (!fb) return setState({ loading: false, fb: null, user: null });
        stop = fb.mod.onAuthStateChanged(fb.auth, (user) => {
          // Email accounts must verify their address first; the backend refuses them until then.
          const ok = user && (user.emailVerified || user.providerData.some((p) => p.providerId !== "password"));
          setState({ loading: false, fb, user: ok ? user : null, unverified: user && !ok ? user : null });
        });
      })
      .catch(() => setState({ loading: false, fb: null, user: null, error: "Sign-in could not start. Reload the page." }));
    return () => stop();
  }, []);

  if (state.loading) return <div className="auth-page"><p className="coach-progress"><span className="coach-spinner" aria-hidden="true" /> Loading…</p></div>;
  if (state.error) return <div className="auth-page"><p className="coach-error" role="alert">{state.error}</p></div>;
  if (!state.fb) return children(null);
  if (!state.user) return <SignIn fb={state.fb} unverified={state.unverified} />;
  return children({ user: state.user, fb: state.fb });
}

function SignIn({ fb, unverified }) {
  const { auth, mod } = fb;
  const withGoogle = fb.providers.includes("google");
  const withEmail = fb.providers.includes("password"); // AUTH_PROVIDERS on the server
  const [email, setEmail] = useState(unverified?.email || "");
  const [password, setPassword] = useState("");
  const [mode, setMode] = useState("signin"); // signin | signup | reset
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(unverified ? { ok: true, text: `Check ${unverified.email} for the verification link, open it, then sign in again here.` } : null);

  async function run(fn) {
    setBusy(true);
    setNote(null);
    try {
      await fn();
    } catch (err) {
      setNote({ ok: false, text: authMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  const google = () => run(async () => {
    const provider = new mod.GoogleAuthProvider();
    provider.setCustomParameters({ prompt: "select_account" });
    await mod.signInWithPopup(auth, provider);
  });

  const submit = (e) => {
    e.preventDefault();
    if (mode === "reset") {
      return run(async () => {
        await mod.sendPasswordResetEmail(auth, email.trim());
        setNote({ ok: true, text: `If there is an account for ${email.trim()}, a reset link is on its way. Check your email.` });
        setMode("signin");
      });
    }
    if (mode === "signup") {
      return run(async () => {
        if (password.length < 8) throw { code: "auth/weak-password" };
        const cred = await mod.createUserWithEmailAndPassword(auth, email.trim(), password);
        await mod.sendEmailVerification(cred.user, { url: window.location.href });
        setNote({ ok: true, text: `Account created. We sent a link to ${email.trim()}: open it to verify your email, then sign in.` });
        await mod.signOut(auth);
        setMode("signin");
        setPassword("");
      });
    }
    return run(async () => {
      const cred = await mod.signInWithEmailAndPassword(auth, email.trim(), password);
      if (!cred.user.emailVerified) {
        await mod.sendEmailVerification(cred.user, { url: window.location.href });
        await mod.signOut(auth);
        setNote({ ok: true, text: `Your email is not verified yet. We sent a new link to ${email.trim()}: open it, then sign in.` });
      }
    });
  };

  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={submit}>
        <a href="/" className="coach-home">← Home</a>
        <h1>Career Companion</h1>
        <p>{mode === "signup" ? "Create your account." : mode === "reset" ? "Reset your password." : "Sign in to keep your profile, resumes and roles in your own account."}</p>

        {mode !== "reset" && withGoogle && (
          <button type="button" className="auth-google" disabled={busy} onClick={google}>Continue with Google</button>
        )}
        {!withEmail && note && <p role={note.ok ? "status" : "alert"} className={note.ok ? "coach-ok" : "coach-alert"}>{note.text}</p>}
        {withEmail && <>
        {withGoogle && mode !== "reset" && <p className="auth-or">or with email</p>}
        <label>Email<input className="coach-input" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} /></label>
        {mode !== "reset" && (
          <label>Password<input className="coach-input" type="password" required minLength={mode === "signup" ? 8 : undefined}
            autoComplete={mode === "signup" ? "new-password" : "current-password"} value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        )}
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : mode === "signup" ? "Create account" : mode === "reset" ? "Send reset link" : "Sign in"}
        </button>
        {note && <p role={note.ok ? "status" : "alert"} className={note.ok ? "coach-ok" : "coach-alert"}>{note.text}</p>}

        <p className="auth-links">
          {mode !== "signin" && <button type="button" className="coach-link" onClick={() => { setMode("signin"); setNote(null); }}>Sign in</button>}
          {mode !== "signup" && <button type="button" className="coach-link" onClick={() => { setMode("signup"); setNote(null); }}>Create an account</button>}
          {mode !== "reset" && <button type="button" className="coach-link" onClick={() => { setMode("reset"); setNote(null); }}>Forgot password?</button>}
        </p>
        </>}
        {!withEmail && <small>First time? Continue with Google creates your account.</small>}
        <small>Your API keys are not part of your account: they stay in this browser tab only.</small>
      </form>
    </div>
  );
}

// The Account card on the Settings page: who is signed in, sign out, password reset, delete account.
export function AccountPanel({ account, apiFetch, onSignedOut }) {
  const { user, fb } = account;
  const { auth, mod } = fb;
  const isPassword = user.providerData.some((p) => p.providerId === "password");
  const [info, setInfo] = useState(null);
  const [note, setNote] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [typed, setTyped] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch("/api/account").then((r) => r.json()).then(setInfo).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function signOut() {
    await mod.signOut(auth);
    onSignedOut();
  }

  async function resetPassword() {
    try {
      await mod.sendPasswordResetEmail(auth, user.email);
      setNote({ ok: true, text: `A password reset link is on its way to ${user.email}.` });
    } catch (err) {
      setNote({ ok: false, text: authMessage(err) });
    }
  }

  async function deleteAccount(e) {
    e.preventDefault();
    setBusy(true);
    setNote(null);
    try {
      // Sign in again first: deleting a sign-in needs a recent one, and it confirms it is really you.
      if (isPassword) await mod.reauthenticateWithCredential(user, mod.EmailAuthProvider.credential(user.email, password));
      else await mod.reauthenticateWithPopup(user, new mod.GoogleAuthProvider());
      const r = await apiFetch("/api/account", { method: "DELETE" });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `Delete failed (${r.status}).`);
      await mod.deleteUser(user);
      onSignedOut();
    } catch (err) {
      setNote({ ok: false, text: authMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <fieldset className="coach-field">
      <legend>Account</legend>
      <p>
        Signed in as <strong>{user.email || user.displayName}</strong> with {isPassword ? "email and password" : "Google"}
        {info?.role === "admin" && <> · <strong>admin</strong></>}
        {info?.created_at && <><br /><small>Account since {String(info.created_at).slice(0, 10)} · {info.saved_resumes} saved resumes · {info.saved_jobs} saved roles</small></>}
      </p>
      <div className="coach-keyrow">
        <button type="button" onClick={signOut}>Sign out</button>
        {isPassword && <button type="button" onClick={resetPassword}>Change password (email link)</button>}
        {!confirming && <button type="button" className="coach-danger" onClick={() => setConfirming(true)}>Delete account…</button>}
      </div>
      {info?.role === "admin" && <AdminList apiFetch={apiFetch} />}
      {confirming && (
        <form className="coach-alert" onSubmit={deleteAccount}>
          <p><strong>Delete your account?</strong> This removes your profile, saved resumes, saved roles, sessions and your sign-in. It cannot be undone. Export your data first if you want a copy.</p>
          <label>Type DELETE to confirm <input className="coach-input" value={typed} onChange={(e) => setTyped(e.target.value)} /></label>
          {isPassword && <label>Your password <input className="coach-input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>}
          {!isPassword && <small>Google will ask you to sign in again to confirm.</small>}
          <div className="coach-keyrow">
            <button type="submit" className="coach-danger" disabled={busy || typed !== "DELETE" || (isPassword && !password)}>{busy ? "Deleting…" : "Delete my account"}</button>
            <button type="button" onClick={() => { setConfirming(false); setTyped(""); setPassword(""); }}>Cancel</button>
          </div>
        </form>
      )}
      {note && <p role={note.ok ? "status" : "alert"} className={note.ok ? "coach-ok" : "coach-error"}>{note.text}</p>}
    </fieldset>
  );
}

function AdminList({ apiFetch }) {
  const [rows, setRows] = useState(null);
  if (!rows) return <button type="button" className="coach-link" onClick={() => apiFetch("/api/admin/accounts").then((r) => r.json()).then((d) => setRows(d.accounts || []))}>Show all accounts (admin)</button>;
  return (
    <table className="coach-compare">
      <thead><tr><th>Email</th><th>Sign-in</th><th>Role</th><th>Created</th><th>Last seen</th></tr></thead>
      <tbody>{rows.map((a) => <tr key={a.user_id}><td>{a.email}</td><td>{a.provider}</td><td>{a.role}</td><td>{String(a.created_at).slice(0, 10)}</td><td>{String(a.last_seen_at).slice(0, 16).replace("T", " ")}</td></tr>)}</tbody>
    </table>
  );
}
