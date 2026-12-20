export function Mark() {
  return <svg width="36" height="34" viewBox="3 0 36 34" aria-hidden="true">
    <path fill="#f4521d" d="M18 14C5-4 37-4 24 14C42 1 45 33 24 20C38 39 5 39 18 20C-1 33-2 2 18 14Z"/><circle fill="#fff4df" cx="21" cy="17" r="3.6"/>
  </svg>;
}

const illustrations = {
  Customer: <>
    <path fill="var(--peach)" d="M7 22 33 9l30 10-26 15Z"/>
    <path fill="var(--cream)" d="m7 22 30 12-1 30L9 51Z"/>
    <path fill="var(--orange)" d="m37 34 26-15-1 30-26 15Z"/>
    <path fill="var(--pen)" d="m19 16 27 12 1 12 5-3V25L25 13Z"/>
    <path d="m15 43 14 7m-13-3 8 4m18 3 15-9M5 13 1 10m10 0L9 4m7 4 1-5"/>
  </>,
  Agent: <>
    <path fill="var(--orange)" d="M8 41C3 1 53-7 59 26l2 9-6 3C54 0 10 10 14 39Z"/>
    <path fill="var(--cream)" d="M17 32C1 31 1 55 19 56Zm36-4c18-4 21 20 4 23Z"/>
    <path fill="var(--pen)" d="M15 32Q18 26 22 31l4 23q-3 6-9 2Zm34-2q1-6 7-4l5 25q-2 5-8 2Z"/>
    <path d="M57 52q0 10-18 10m-29-20 1 5m53-12v5M62 15l5-4m-2 9 6-1M58 9l1-5"/>
    <path fill="var(--orange)" d="M30 60q1-4 9-2 5 1 1 6-9 4-10-4Z"/>
  </>,
  Admin: <>
    <path fill="var(--orange)" d="m6 19 6-6 51-5 4 43-5 7-52 5Z"/>
    <path fill="var(--cream)" d="m6 19 52-6 4 45-52 5Z"/>
    <path d="m58 13 5-5M20 28l2 24m10-26 3 25m10-27 3 25M19 9l-3-6m9 5 1-5M11 12 5 9"/>
    <path fill="var(--orange)" d="M15 33q0-4 11-3l1 7-11 1Zm26 0 11-1 1 7-11 1Z"/>
    <path fill="var(--pen)" d="m29 43 11-2 1 7-11 1Z"/>
  </>,
};

export function PortalArt({ role }) {
  return <svg viewBox="0 0 72 70" width="66" height="64" fill="none" aria-hidden="true"
    stroke="var(--pen)" strokeWidth="2.05" strokeLinejoin="round" strokeLinecap="round">
    {illustrations[role]}
  </svg>;
}

const shapes = {
  diagonal: <path d="M5.5 18.5 18 6M6 6h12v12"/>,
  down: <path d="M12 3v17m-7-7 7 7 7-7"/>,
  up: <path d="M12 21V4m-7 7 7-7 7 7"/>,
  github: <path stroke="none" fill="currentColor" d="M12 .9a11.4 11.4 0 0 0-3.6 22.2c.57.1.78-.24.78-.54V20.4c-3.2.7-3.87-1.35-3.87-1.35-.52-1.32-1.27-1.67-1.27-1.67-1.04-.71.08-.7.08-.7 1.14.08 1.75 1.18 1.75 1.18 1.02 1.74 2.67 1.24 3.33.95.1-.74.4-1.24.73-1.53-2.54-.29-5.22-1.27-5.22-5.66 0-1.25.45-2.28 1.18-3.08-.12-.29-.51-1.46.11-3.04 0 0 .96-.31 3.15 1.17a10.94 10.94 0 0 1 5.72 0c2.18-1.48 3.14-1.17 3.14-1.17.63 1.58.23 2.75.12 3.04.73.8 1.17 1.83 1.17 3.08 0 4.4-2.68 5.36-5.23 5.65.41.35.78 1.05.78 2.12v3.17c0 .3.2.64.79.53A11.4 11.4 0 0 0 12 .9Z"/>,
};

export function Icon({ name, size = 18 }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{shapes[name]}</svg>;
}
