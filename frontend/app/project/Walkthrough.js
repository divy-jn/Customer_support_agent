"use client";

import { useState } from "react";
import Link from "next/link";
import AgentMap from "./AgentMap";
import { Icon } from "./Icons";
import styles from "./home.module.css";

const chat = ["Chat", "Send request", "Next.js sends the message over a WebSocket. FastAPI checks who is signed in."];
const route = ["LangGraph", "Find order", "The order agent identifies which order the customer means. If it’s unclear, it asks for more details."];

const examples = [
  {
    label: "Track an order",
    question: "Where’s my order #1042?",
    answer: "Order #1042 has shipped. Your tracking number is TRK1042.",
    steps: [chat, route,
      ["Orders", "Read order", "Order tools check ownership and read the shipping status and tracking number from PostgreSQL."],
      ["Reply", "Show status", "The AI uses the saved order details to answer in the same chat."],
    ],
  },
  {
    label: "Cancel an order",
    question: "Can I cancel order #1043?",
    action: "Customer selects a reason and confirms the order.",
    answer: "Order #1043 shipped before you confirmed. It can no longer be cancelled.",
    steps: [chat, route,
      ["Customer", "Confirm order", "The customer picks a reason and confirms the exact order. Asking a question alone cannot cancel it."],
      ["PostgreSQL", "Check eligibility", "The database locks the order and checks its owner and current shipment status. If it has shipped, it stays unchanged."],
    ],
  },
  {
    label: "Ask for a human",
    question: "I’m missing an item. Can I speak to a person?",
    author: "Support specialist",
    answer: "I can see your report about the missing item. I’ll review the order with you.",
    steps: [chat,
      ["LangGraph", "Request help", "The agent recognises the request for a person and starts a handoff."],
      ["FastAPI", "Open a ticket", "The system links the ticket to the conversation, so staff can read the earlier messages."],
      ["WebSocket", "Agent joins", "The specialist takes over the same chat. Automated replies pause while they are in charge."],
    ],
  },
];

export default function Walkthrough() {
  const [index, setIndex] = useState(0);
  const example = examples[index];
  return (
    <section className={styles.design} id="design" aria-labelledby="design-title">
      <h2 id="design-title">How it works</h2>
      <p>Pick a sample conversation. All order details here are fictional.</p>
      <div role="group" aria-label="Sample request" className={styles.options}>
        {examples.map(({ label }, i) => (
          <button key={label} type="button" aria-pressed={i === index}
            onClick={() => setIndex(i)}>{label}</button>
        ))}
      </div>
      <div className={styles.example}>
        <div className={styles.dialogue} aria-live="polite" aria-atomic="true">
          <p><strong>Customer</strong>{example.question}</p>
          {example.action && <small>{example.action}</small>}
          <p><strong>{example.author || "AI agent"}</strong>{example.answer}</p>
        </div>
        <AgentMap key={example.label} steps={example.steps} />
      </div>
      <Link href="/support" className={styles.open}>Try it in customer chat <Icon name="diagonal" /></Link>
    </section>
  );
}
