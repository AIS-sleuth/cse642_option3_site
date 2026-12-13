import { createRoot } from "react-dom/client";
import Landing from "./Landing.jsx";
import Ask from "./Ask.jsx";
import Coach from "./Coach.jsx";
import { AuthGate } from "./SignIn.jsx";
import "./styles.css";

// No router library: "/" is the landing page, "/ask" the Session 3 chat, "/coach" the Session 9 LangGraph graph.
// /coach is behind sign-in when the server has it on (AUTH_PROJECT_ID); otherwise it opens straight away.
const path = window.location.pathname;
const page = path.startsWith("/coach") ? <AuthGate>{(account) => <Coach account={account} />}</AuthGate>
  : path.startsWith("/ask") ? <Ask /> : <Landing />;
createRoot(document.getElementById("root")).render(page);
