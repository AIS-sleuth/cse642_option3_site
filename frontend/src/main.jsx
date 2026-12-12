import { createRoot } from "react-dom/client";
import Landing from "./Landing.jsx";
import Ask from "./Ask.jsx";
import Coach from "./Coach.jsx";
import "./styles.css";

// No router library: "/" is the landing page, "/ask" the Session 3 chat, "/coach" the Session 9 LangGraph graph.
const path = window.location.pathname;
const Page = path.startsWith("/coach") ? Coach : path.startsWith("/ask") ? Ask : Landing;
createRoot(document.getElementById("root")).render(<Page />);
