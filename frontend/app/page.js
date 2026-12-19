import Link from "next/link";
import ThemeToggle from "./components/ThemeToggle";
import AgentMap from "./project/AgentMap";
import Walkthrough from "./project/Walkthrough";
import { Icon, Mark } from "./project/Icons";
import styles from "./project/home.module.css";

export const metadata = {
  title: "Customer Support Agent · Divy Jain",
  icons: { icon: "/agent-mark.svg" },
  description: "Explore how an AI agent handles order questions, cancellations and handoffs. Try the customer, agent and admin portals.",
};

const portals = [
  { name: "Customer", icon: "chat", path: "/support", hint: "Ask “Where’s my latest order?” or report a delivery issue." },
  { name: "Agent", icon: "headset", path: "/agent", hint: "Review tickets and join a live conversation." },
  { name: "Admin", icon: "sliders", path: "/admin", hint: "Explore the knowledge base and activity logs." },
];

export default function ProjectHome() {
  return (
    <div className={styles.home} id="top">
      <header className={styles.header}>
        <div className={styles.wrap}>
          <a className={styles.brand} href="#top"><Mark />Customer Support Agent</a>
          <nav aria-label="Project">
            <a href="#story">My story</a>
            <a href="#design">How it works</a>
            <a href="#portals">Portals</a>
          </nav>
          <ThemeToggle />
          <a className={styles.github} href="https://github.com/divy-jn/Customer_support_agent"
             target="_blank" rel="noopener noreferrer" aria-label="View project on GitHub">
            <Icon name="github" size={19} /><span>GitHub</span><Icon name="diagonal" size={15} />
          </a>
        </div>
      </header>

      <main className={styles.wrap}>
        <section className={styles.hero} aria-labelledby="title">
          <div className={styles.intro}>
            <p className={styles.eyebrow}>A project by Divy Jain</p>
            <h1 id="title">Customer<br />Support <span>Agent</span></h1>
            <p className={styles.lede}>
              I built an AI agent that tracks orders, handles cancellations and brings in a human
              when needed, so customers don’t have to repeat their story.
            </p>
            <div className={styles.actions}>
              <a className={styles.primary} href="#portals">Try the demo <Icon name="down" /></a>
              <a className={styles.secondary} href="#design"><Icon name="flow" /> How it works</a>
            </div>
          </div>
          <AgentMap />
        </section>

        <section id="portals" className={styles.portals} aria-labelledby="portal-title">
          <div className={styles.sectionBar}>
            <h2 id="portal-title">Choose a portal</h2>
            <p>Sign in or use a test account in any portal.</p>
          </div>
          <div className={styles.cards}>
            {portals.map(({ name, path, hint, icon }) => (
              <Link key={name} href={path} className={styles.card} aria-label={name + " portal"}>
                <span className={styles.tile}><Icon name={icon} size={24} /></span>
                <span><strong>{name}</strong><span className={styles.hint}>{hint}</span></span>
                <Icon name="diagonal" size={19} />
              </Link>
            ))}
          </div>
        </section>

        <section id="story" className={styles.story} aria-labelledby="story-title">
          <div>
            <p className={styles.eyebrow}>My story</p>
            <h2 id="story-title">Why explain the same problem twice?</h2>
          </div>
          <div className={styles.copy}>
            <p>I use apps like Zomato, Swiggy, Flipkart and Zepto for everyday orders. They got me thinking
              about a moment that can happen in any support chat. You explain what went wrong, share
              your order number and then start over when someone joins the conversation.</p>
            <h3>What I wanted to change</h3>
            <p>I wanted customers to ask a simple question and get an answer from their actual order.
              If they need a person, that person should already have the conversation in front of them.</p>
            <h3>Where I drew the line</h3>
            <p>Asking whether an order can be cancelled is different from cancelling it.
              I designed the agent to explain the options, show the exact order and wait for a
              separate confirmation before making a change.</p>
          </div>
        </section>
        <Walkthrough />
      </main>
      <footer className={styles.wrap}>
        <span><Mark /> Built by Divy Jain</span>
        <a href="#top">Back to top <Icon name="up" size={16} /></a>
      </footer>
    </div>
  );
}
