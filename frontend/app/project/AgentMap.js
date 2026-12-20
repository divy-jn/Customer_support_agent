"use client";

import { useState } from "react";
import styles from "./home.module.css";

export default function AgentMap({ steps }) {
  const [active, setActive] = useState(null);
  return (
    <figure className={styles.map} onKeyDown={(event) => {
      if (event.key === "Escape") setActive(null);
    }}>
      <figcaption>Follow the request</figcaption>
      <ol aria-label="Request path">
        {steps.map(([name, label], index) => (
          <li key={name}>
            <button type="button" aria-label={name} aria-pressed={active === index}
              aria-controls="step-detail" onClick={() => setActive(active === index ? null : index)}>
              <span>{name}</span>{label}
            </button>
          </li>
        ))}
      </ol>
      <p id="step-detail" aria-live="polite">{active === null
        ? "Select a step to see what happens behind the scenes."
        : steps[active][2]}</p>
    </figure>
  );
}
