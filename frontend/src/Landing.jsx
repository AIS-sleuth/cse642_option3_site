import { content } from "./content.js";

// The home page ("/"): what Career Companion does, the six steps, and who built it.
export default function Landing() {
  return (
    <div className="page">
      <nav>
        <span>{content.name}</span>
        <a href={content.start.href}>Open the app →</a>
      </nav>
      <h1>{content.headline}</h1>
      <p className="intro">{content.intro}</p>
      <a className="cta" href={content.start.href}>{content.start.label}</a>

      <h2>The six steps</h2>
      {content.steps.map((s) => (
        <div className="skill" key={s.title}>
          <strong>{s.title}</strong>
          <span>{s.note}</span>
        </div>
      ))}

      <h2>Good to know</h2>
      {content.notes.map((s) => (
        <div className="skill" key={s.title}>
          <strong>{s.title}</strong>
          <span>{s.note}</span>
        </div>
      ))}

      <footer className="credit">
        <p>
          {content.contributor.role}: <strong>{content.contributor.name}</strong>
          {" · "}<a href={content.contributor.linkedin} target="_blank" rel="noreferrer">LinkedIn</a>
        </p>
        <p><small><a href={content.credit.href} target="_blank" rel="noreferrer">{content.credit.label}</a></small></p>
      </footer>
    </div>
  );
}
