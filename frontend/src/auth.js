// Sign-in with Google Identity Platform (Firebase Authentication).
// The server says whether sign-in is on (/api/auth/config, from Cloud Run settings, never from the code).
// When it is on, every /api call carries the signed-in person's short-lived ID token:
// `Authorization: Bearer <token>`. The backend checks it and uses the account id as the owner of the data.
// The Firebase SDK is loaded only when sign-in is on, so local development stays as it was.

let fb = null; // { auth, mod } once sign-in is on: the Firebase Auth instance and the firebase/auth module

export async function loadAuth() {
  const cfg = await fetch("/api/auth/config").then((r) => r.json()).catch(() => ({ enabled: false }));
  if (!cfg.enabled) return null;
  const [{ initializeApp }, mod] = await Promise.all([import("firebase/app"), import("firebase/auth")]);
  const app = initializeApp({ apiKey: cfg.apiKey, authDomain: cfg.authDomain, projectId: cfg.projectId });
  const auth = mod.getAuth(app);
  await mod.setPersistence(auth, mod.browserLocalPersistence); // stay signed in on this browser until Sign out
  fb = { auth, mod, providers: cfg.providers || ["google"] };
  return fb;
}

export function signedInUid() {
  return fb?.auth.currentUser?.uid || "";
}

// fetch for the API: adds the sign-in token (Firebase refreshes it before it expires).
export async function apiFetch(url, options = {}) {
  const user = fb?.auth.currentUser;
  if (!user || !String(url).startsWith("/api/")) return fetch(url, options);
  const token = await user.getIdToken();
  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  return fetch(url, { ...options, headers });
}

// Opens an /api page (such as a resume's text) in a new tab with the sign-in token, as a blob.
export async function openApiText(url) {
  const win = window.open("", "_blank"); // opened now, inside the click, so pop-up blockers allow it
  try {
    const r = await apiFetch(url);
    const text = await r.text();
    const blob = new Blob([r.ok ? text : `Could not open it (${r.status}).`], { type: "text/plain;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    if (win) win.location.href = href;
    else window.location.href = href;
    setTimeout(() => URL.revokeObjectURL(href), 60_000);
  } catch {
    if (win) win.close();
  }
}

export function signInEnabled() {
  return Boolean(fb);
}

export function authFns() {
  return fb;
}

// Plain-language messages for the Firebase errors people actually see.
export function authMessage(err) {
  const code = err?.code || "";
  const map = {
    "auth/invalid-credential": "That email and password do not match an account.",
    "auth/wrong-password": "That email and password do not match an account.",
    "auth/user-not-found": "That email and password do not match an account.",
    "auth/email-already-in-use": "There is already an account with that email: sign in instead, or reset the password.",
    "auth/weak-password": "Use a longer password: at least 8 characters.",
    "auth/invalid-email": "That email address does not look right.",
    "auth/too-many-requests": "Too many tries. Wait a few minutes, or reset your password.",
    "auth/popup-closed-by-user": "The Google window was closed before sign-in finished.",
    "auth/popup-blocked": "The browser blocked the Google window: allow pop-ups for this site and try again.",
    "auth/unauthorized-domain": "This web address is not on the sign-in allow list yet (Identity Platform > Settings > Authorized domains).",
    "auth/operation-not-allowed": "This sign-in method is not turned on yet (Identity Platform > Providers).",
    "auth/requires-recent-login": "For safety, sign in again first.",
    "auth/network-request-failed": "No connection to Google sign-in. Check your network and try again.",
  };
  return map[code] || err?.message || "Sign-in did not work. Try again.";
}
