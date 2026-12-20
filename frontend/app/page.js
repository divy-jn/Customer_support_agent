import Image from "next/image";
import Link from "next/link";
import { Newsreader } from "next/font/google";
import ThemeToggle from "./components/ThemeToggle";
import Walkthrough from "./project/Walkthrough";
import { Icon, Mark, PortalArt } from "./project/Icons";
import styles from "./project/home.module.css";

const serif = Newsreader({
  subsets: ["latin"], style: ["normal", "italic"], axes: ["opsz"], variable: "--newsreader",
});

export const metadata = {
  title: "Customer Support Agent · Divy Jain",
  icons: { icon: "/agent-mark.svg" },
  description: "Explore how an AI agent handles order questions, cancellations and handoffs. Try the customer, agent and admin portals.",
};

const portals = [
  { name: "Customer", path: "/support", hint: "Track an order or get help" },
  { name: "Agent", path: "/agent", hint: "Pick up a chat or ticket" },
  { name: "Admin", path: "/admin", hint: "Manage knowledge and logs" },
];

export default function ProjectHome() {
  return (
    <div className={serif.variable + " " + styles.home} id="top">
      <header className={styles.header}>
        <div className={styles.wrap}>
          <a className={styles.brand} href="#top"><Mark />Divy Jain</a>
          <nav aria-label="Project">
            <a href="#story">My story</a>
            <a href="#design">How it works</a>
            <a href="#portals">Portals</a>
          </nav>
          <a className={styles.github} href="https://github.com/divy-jn/Customer_support_agent"
             target="_blank" rel="noopener noreferrer" aria-label="View project on GitHub">
            <Icon name="github" size={19} /><span>GitHub</span><Icon name="diagonal" size={15} />
          </a>
          <ThemeToggle className={styles.theme} />
        </div>
      </header>

      <main className={styles.wrap}>
        <section className={styles.hero} aria-labelledby="title">
          <div className={styles.intro}>
            <h1 id="title">Customer<br />Support <em>Agent<svg aria-hidden="true" viewBox="0 0 224 21" fill="currentColor">
              <path d="M1 16Q83 -5 196 5Q230 9 220 14Q129 6 52 15L7 20Q-2 20 1 16Z"/>
            </svg></em></h1>
            <p className={styles.lede}>
              I built an AI agent to track orders and handle cancellations. When you need a person, they can pick up the same chat.
            </p>
            <div className={styles.actions}>
              <a className={styles.primary} href="#portals">Try the demo <Icon name="down" /></a>
              <a className={styles.secondary} href="#design">How it works</a>
            </div>
          </div>
          <Image className={styles.art} src="/support-desk.webp" alt="" preload
            width={1536} height={1024} sizes="(max-width: 760px) 94vw, (max-width: 1350px) 48vw, 660px" />
        </section>

        <section id="portals" className={styles.portals} aria-labelledby="portal-title">
          <div className={styles.sectionBar}>
            <h2 id="portal-title">Choose a portal</h2>
            <p>Sign in or use a test account.</p>
          </div>
          <div className={styles.links}>
            {portals.map(({ name, path, hint }) => (
              <Link key={name} href={path} className={styles.portal} aria-label={name + " portal"}>
                <PortalArt role={name} />
                <span><strong>{name} <Icon name="diagonal" size={20} /></strong><span className={styles.hint}>{hint}</span></span>
              </Link>
            ))}
          </div>
        </section>

        <section id="story" className={styles.story} aria-labelledby="story-title">
          <div>
            <p className={styles.kicker}>My story</p>
            <h2 id="story-title">Why explain the same problem <em>twice?</em></h2>
          </div>
          <div className={styles.copy}>
            <p>I use apps like Zomato, Swiggy, Flipkart and Zepto for everyday orders.
              That got me thinking about a familiar moment in support chats. You’ve described
              the problem, shared your order number and sent a photo. Then a person joins
              and asks what happened.</p>
            <p>I wanted to build a chat where the next person could pick up where the AI
              left off, with the order and conversation already in front of them.</p>
            <h3>When should the AI stop?</h3>
            <p>“Can I cancel my order?” is a question. I designed the agent to explain the options,
              ask for a reason and show the exact order. The customer decides whether to confirm.</p>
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
