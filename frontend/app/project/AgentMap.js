"use client";

import { useState } from "react";
import styles from "./home.module.css";

const nodes = [
  ["Chat", 103, 101, "Customers ask questions in the chat window."],
  ["Orders", 517, 101, "Order tools check ownership and shipment status."],
  ["Human support", 103, 345, "A specialist can take over the same conversation."],
  ["Records", 517, 345, "PostgreSQL stores orders, tickets and confirmed actions."],
  ["AI agent", 310, 211, "The agent chooses a tool based on what the customer asks."],
];

export default function AgentMap() {
  const [selected, setSelected] = useState(null);
  return (
    <figure className={styles.map} aria-label="Interactive map of the support system"
      onMouseLeave={() => setSelected(null)} onKeyDown={(e) => { if (e.key === "Escape") setSelected(null); }}>
      <svg className={styles.diagram} viewBox="0 0 620 460" aria-hidden="true" fill="none" strokeLinejoin="round" strokeLinecap="round">
        <defs>
          <linearGradient id="ceramic" x2="0.35" y2="1">
            <stop stopColor="#fff"/><stop offset=".55" stopColor="#f5f9ff"/><stop offset="1" stopColor="#b5ccf5"/>
          </linearGradient>
          <linearGradient id="edge">
            <stop stopColor="#c6daf9"/><stop offset=".48" stopColor="#eef5ff"/><stop offset=".55" stopColor="#b4cdf6"/><stop offset="1" stopColor="#8eafe6"/>
          </linearGradient>
          <linearGradient id="ocean" x1=".1" y1=".1" x2=".75" y2="1">
            <stop stopColor="#669aff"/><stop offset=".4" stopColor="#3066ff"/><stop offset="1" stopColor="#123dc6"/>
          </linearGradient>
          <linearGradient id="rim">
            <stop stopColor="#163dc1"/><stop offset=".46" stopColor="#437cff"/><stop offset=".55" stopColor="#2455e7"/><stop offset="1" stopColor="#0b289c"/>
          </linearGradient>
          <radialGradient id="visor" cx=".35" cy=".1" r=".9">
            <stop stopColor="#284580"/><stop offset="1" stopColor="#09183e"/>
          </radialGradient>
          <filter id="shade" x="-60%" y="-60%" width="220%" height="230%">
            <feDropShadow dx="0" dy="10" stdDeviation="10" floodColor="#2756bc" floodOpacity=".18"/>
          </filter>
          <filter id="soft" x="-70%" y="-100%" width="240%" height="300%"><feGaussianBlur stdDeviation="7"/></filter>
          <path id="surface" d="M-65-6 -12-35Q0-41 12-35L65-6Q76 0 65 6L12 35Q0 41-12 35L-65 6Q-76 0-65-6Z"/>
          <path id="side" d="M-70.5 0v10q0 4 6 7l53 29q11.5 6 23 0l53-29q6-3 6-7V0Z"/>
          <g id="pad" stroke="#9eb9ea" strokeWidth="1.2">
            <use href="#side" fill="url(#edge)"/><use href="#surface" fill="url(#ceramic)"/>
            <use href="#surface" transform="scale(.95)" stroke="white" strokeWidth="2"/>
          </g>
          <g id="core">
            <use href="#side" fill="url(#rim)" stroke="#193ebd" strokeWidth=".75"/>
            <use href="#surface" fill="url(#ocean)" stroke="#77abff"/>
            <use href="#surface" transform="scale(.95)" stroke="#99baff" strokeOpacity=".5"/>
            <path d="M-51 19l11 6" stroke="#9eeaff" strokeWidth="2.2"/>
            <path d="M49 20l1-.5m5-3 1-.5" stroke="#aedaff" strokeWidth="2.2"/>
          </g>
          <g id="disk" stroke="#7396d6" strokeWidth="1.25">
            <path d="M-35 0v18a35 14 0 0 0 70 0V0" fill="url(#edge)"/>
            <ellipse rx="35" ry="14" fill="url(#ceramic)"/>
            <path d="M-23 17v2m7 0v2" stroke="#2f63ed" strokeWidth="3"/>
          </g>
          <g id="wire">
            <path d="M104 125 189 174Q198 179 207 174L231 160Q240 155 249 160L310 195" />
            <path d="M104 369 186 322Q197 316 206 321L227 333Q239 340 249 334L310 298" />
          </g>
          <g id="pin">
            <circle r="9" fill="#3872ff" fillOpacity=".14"/>
            <circle r="4.7" fill="#3872ff" stroke="white" strokeWidth="1.7"/>
          </g>
        </defs>

        <g stroke="#86aafe" strokeWidth="1.6" strokeDasharray="5 5">
          <use href="#wire"/><use href="#wire" transform="translate(620) scale(-1 1)"/>
        </g>
        <use href="#pin" x="192" y="175"/><use href="#pin" x="428" y="175"/>
        <use href="#pin" x="192" y="320"/><use href="#pin" x="428" y="320"/>
        <g stroke="#739af5" strokeWidth="1.7">
          <path d="M184 67h10m-5-5v10M431 367h10m-5-5v10M37 254h9m-4-4v9M563 221h10m-5-5v10"/>
          <circle cx="387" cy="58" r="3"/><circle cx="272" cy="396" r="3"/>
        </g>
        <g filter="url(#shade)">
          <use href="#pad" x="103" y="120"/><use href="#pad" x="517" y="120"/>
          <use href="#pad" x="103" y="365"/><use href="#pad" x="517" y="365"/>
        </g>
        {/* Customer messages */}
        <g transform="translate(103 94)">
          <path d="M-32-49 5-60Q20-64 20-48V-18Q20-7 8-3L-19 5-34 24V10Q-47 13-47 0V-31Q-47-45-32-49Z" fill="url(#ocean)" stroke="#275def" strokeWidth="1.4"/>
          <path d="m-34-27 39-12m-39 23 23-7" stroke="white" strokeWidth="4"/>
          <g transform="matrix(1 .27 0 1 -5 -31)">
            <path d="M12 0H37Q50 0 50 13V28Q50 39 42 40V52L28 40H12Q0 40 0 28V12Q0 0 12 0Z" fill="url(#ceramic)" stroke="#7da6f1" strokeWidth="1.6"/>
            <path d="M14 20h.1M25 20h.1M36 20h.1" stroke="#2456db" strokeWidth="5"/>
          </g>
        </g>
        {/* Parcel with a wraparound shipping label */}
        <g transform="translate(517 94)" stroke="#c48b4f" strokeWidth="1.2">
          <path d="M-41-25 0-48 41-25 0-2Z" fill="#ffdfaf"/>
          <path d="M-41-25 0-2V43L-41 20Z" fill="#f3bd78"/>
          <path d="M41-25 0-2V43L41 20Z" fill="#d99755"/>
          <path d="M-28-32-13-41 28-18 13-9Z" fill="#fff0d1" stroke="none"/>
          <path d="M13-9 28-18V-2L13 6Z" fill="#ffdda4" stroke="none"/>
          <path d="m-34-3 19 10v16l-19-10Z" fill="#fffaf2" stroke="none"/>
          <path d="m-30 4 10 5m-10 0 6 3" stroke="#a47749" strokeWidth="1.8"/>
          <path d="m-20-36 40 22" stroke="#a57546"/>
        </g>
        {/* Agent headset */}
        <g transform="translate(103 343)">
          <path d="M-38 2v-16a38 38 0 0 1 76 0V2" stroke="#2142a3" strokeWidth="11"/>
          <path d="M-39 0v-16a38 38 0 0 1 76 0V0" stroke="#5483ff" strokeWidth="6"/>
          <path d="M-31-35Q-7-64 23-43" stroke="#9bbcff" strokeWidth="3"/>
          <g transform="rotate(-8 -36 0)">
            <rect x="-48" y="-14" width="24" height="39" rx="11" fill="url(#ocean)"/>
            <rect x="-37" y="-15" width="15" height="41" rx="7.5" fill="url(#visor)"/>
          </g>
          <g transform="rotate(8 36 0)">
            <rect x="22" y="-15" width="15" height="41" rx="7.5" fill="url(#visor)"/>
            <rect x="29" y="-14" width="21" height="39" rx="10" fill="url(#ocean)"/>
          </g>
          <path d="M42 10Q40 36 6 35" stroke="#183a8a" strokeWidth="4"/>
          <rect x="-6" y="30" width="20" height="10" rx="5" fill="#2152d7"/>
        </g>
        <g transform="translate(517 308)">
          <use href="#disk" y="36"/><use href="#disk" y="18"/><use href="#disk"/>
          <ellipse rx="30" ry="10.5" stroke="white" strokeWidth="1.5"/>
        </g>

        {/* Central routing agent */}
        <g filter="url(#shade)">
          <use href="#pad" transform="translate(310 270) scale(1.59)"/>
          <use href="#core" transform="translate(310 245) scale(1.59)"/>
          <use href="#core" transform="translate(310 221) scale(1.59)"/>
        </g>
        <ellipse cx="310" cy="221" rx="64" ry="21" fill="#062476" opacity=".53" filter="url(#soft)"/>
        <g transform="translate(310 161)" filter="url(#shade)">
          <path d="M0-49V-76" stroke="#4573dc" strokeWidth="5"/>
          <circle cy="-78" r="9" fill="url(#ocean)" stroke="#3260c7"/>
          <circle cx="-2" cy="-81" r="2.6" fill="white" opacity=".7"/>
          <rect x="-93" y="-16" width="186" height="55" rx="22" fill="url(#rim)" stroke="#2349b6" strokeWidth="1.5"/>
          <rect x="-80" y="-54" width="160" height="121" rx="51" fill="url(#ceramic)" stroke="#92b2ec" strokeWidth="1.6"/>
          <path d="M-73-15Q-64-49-27-49H25" stroke="white" strokeWidth="4"/>
          <rect x="-65" y="-30" width="130" height="81" rx="36" fill="url(#visor)" stroke="#7192d7" strokeWidth="2"/>
          <path d="M-55-6Q-47-25-24-24H20" stroke="#678ad0" opacity=".52" strokeWidth="2"/>
          <path d="M-26 4v12M26 4v12" stroke="#56cdff" strokeWidth="12"/>
          <path d="M-26 4v5M26 4v5" stroke="#acf5ff" strokeWidth="7"/>
          <path d="M-9 24Q0 32 9 24" stroke="#8be9ff" strokeWidth="3.5"/>
        </g>
      </svg>
      {nodes.map(([label, x, y, info], index) => (
        <button key={label} type="button" aria-label={label} aria-expanded={selected === index}
          aria-controls={"node-" + index} aria-describedby={"node-" + index} className={styles.hotspot}
          style={{ left: (x / 620 * 100) + "%", top: (y / 460 * 100) + "%" }}
          onClick={() => setSelected(selected === index ? null : index)}
          onBlur={() => setSelected(null)}>
          <span className={styles.tooltip} hidden={selected !== index} id={"node-" + index}>
            <strong>{label}</strong>{info}
          </span>
        </button>
      ))}
      <figcaption>Select an icon to explore</figcaption>
    </figure>
  );
}
