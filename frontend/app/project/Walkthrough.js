"use client";

import { useState } from "react";
import Link from "next/link";
import { Icon } from "./Icons";
import styles from "./home.module.css";

const examples = [
  {
    label: "Track an order",
    question: "Where’s my order #1042?",
    steps: [["LangGraph", "Order agent"], ["PostgreSQL", "Read order"], ["WebSocket", "Show status"]],
    detail: "FastAPI checks the signed-in customer. The order agent looks up that customer’s order in PostgreSQL and builds the answer from the saved status and tracking number.",
    answer: "Order #1042 has shipped. Your tracking number is TRK1042.",
  },
  {
    label: "Cancel an order",
    question: "Can I cancel order #1043?",
    steps: [["LangGraph", "Order agent"], ["Customer", "Confirm order"], ["PostgreSQL", "Check eligibility"]],
    detail: "The customer picks a reason and confirms the exact order. Only then does the database check ownership and shipment status under a lock. If the order has already shipped, it stays unchanged.",
    answer: "Order #1043 shipped before you confirmed. It can no longer be cancelled.",
  },
  {
    label: "Ask for a human",
    question: "I’m missing an item. Can I speak to a person?",
    steps: [["LangGraph", "Request help"], ["FastAPI", "Open a ticket"], ["WebSocket", "Agent joins"]],
    detail: "When the customer requests a person, the system links the conversation to a support ticket. A specialist can read the earlier messages and take over the same chat. Automated replies pause while the specialist is in charge.",
    answer: "I can see your report about the missing item. I’ll review the order with you.",
  },
];

export default function Walkthrough() {
  const [index, setIndex] = useState(0);
  const example = examples[index];
  return (
    <section className={styles.design} id="design" aria-labelledby="design-title">
      <p className={styles.eyebrow}>System design</p>
      <h2 id="design-title">How it works</h2>
      <p>Choose a sample request to follow it through the system. These examples use fictional data.</p>
      <div role="group" aria-label="Sample request" className={styles.options}>
        {examples.map(({ label }, i) => (
          <button key={label} type="button" aria-pressed={i === index}
            onClick={() => setIndex(i)}>{label}</button>
        ))}
      </div>
      <div className={styles.example} aria-live="polite" aria-atomic="true">
        <div className={styles.dialogue}>
          <p><strong>Customer</strong>{example.question}</p>
          <p><strong>{index === 2 ? "Support specialist" : "AI agent"}</strong>{example.answer}</p>
        </div>
        <div>
          <ol aria-label="Request path" className={styles.path}>
            <li><span>Next.js</span>Chat</li>
            {example.steps.map(([system, label]) => (
              <li key={label}><span>{system}</span>{label}</li>
            ))}
          </ol>
          <p>{example.detail}</p>
        </div>
      </div>
      <Link href="/support" className={styles.open}>Try it in customer chat <Icon name="diagonal" /></Link>
    </section>
  );
}
