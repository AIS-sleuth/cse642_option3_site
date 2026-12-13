// Everything the home page says lives here. Edit this file (or ask your coding agent to) and the
// page updates. Public content only: no private email, phone or keys.
export const content = {
  name: "Career Companion",
  headline: "From your resume to the interview, one step at a time.",
  intro:
    "Upload your resume and Career Companion builds your skills profile, finds the roles that fit, tailors your " +
    "resume for each one, drafts STAR stories, and runs a mock interview. Sign in with Google to keep your work in your own account.",
  start: { label: "Start with your resume", href: "/coach" },
  steps: [
    { title: "1. Create Profile from Resume", note: "Upload a PDF, Word or text resume, or answer six questions. It becomes a skills profile you can check." },
    { title: "2. Select & Confirm Profile", note: "Keep several versions of your resume and choose the one your profile comes from." },
    { title: "3. Match Profile to Roles", note: "Paste job posts or read them from a link. See ranked roles, your skill gaps, and which of your resumes fits each role best." },
    { title: "4. Update Resume for Role", note: "Get a tailored draft for the role you pick, then approve, edit or reject it. Claims your profile can't back up are flagged." },
    { title: "5. STAR for Interview & Update Resume", note: "The role's three biggest needs, each with a STAR story and a resume line to fill in with your own details." },
    { title: "6. Interview Prep", note: "A five-question mock interview for the role, with a scorecard and what to work on next." },
  ],
  notes: [
    { title: "Your key, your tab", note: "Bring an OpenRouter or Anthropic API key. It stays in your browser tab only and is never saved on the server. The Offline demo needs no key." },
    { title: "Your account", note: "Sign in with Google. Your profile, resumes and roles are yours alone, and you can export them or delete your account at any time." },
    { title: "Built with", note: "LangGraph agents, FastAPI, React, Postgres (Supabase), Google Cloud Run and Google Identity Platform." },
  ],
  contributor: {
    name: "Lambert Ma",
    role: "Contributor",
    linkedin: "https://www.linkedin.com/in/lambertma",
  },
  credit: { label: "Modified and forked from the CSE 642 agentic app course starter", href: "https://github.com/pingwu/cse642-agentic-app" },
};
