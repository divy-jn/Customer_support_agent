export function Mark() {
  return (
    <svg width="34" height="34" viewBox="0 0 36 36" fill="none" aria-hidden="true">
      <path fill="#2959ed" d="M3 14C3 7 8 3 15 3h6c8 0 13 5 13 13v2c0 8-5 13-13 13h-7L6 35v-8c-2-2-3-5-3-9Z"/>
      <path stroke="white" strokeWidth="3.6" strokeLinecap="round" d="M13.75 14v5m9-5v5"/>
    </svg>
  );
}

const shapes = {
  chat: <path d="M20.8 11.3a8.5 8.5 0 0 1-8.9 8.2 10 10 0 0 1-3.4-.6l-5 1.6 1.4-4.8a8 8 0 0 1-1.5-4.4C3.4 6.8 7.1 3 12 3s8.8 3.8 8.8 8.3ZM8 11.4h.1m3.8 0h.1m3.8 0h.1"/>,
  headset: <path d="M3 14v-2a9 9 0 1 1 18 0v3m-18-2a2 2 0 0 1 2-2h2v7H5a2 2 0 0 1-2-2zm18 0a2 2 0 0 0-2-2h-2v7h2a2 2 0 0 0 2-2zm-1 5q0 3-4 3h-3"/>,
  sliders: <path d="M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10M11 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm6 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm-6 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z"/>,
  diagonal: <path d="M5.5 18.5 18 6M6 6h12v12"/>,
  down: <path d="M12 3v17m-7-7 7 7 7-7"/>,
  up: <path d="M12 21V4m-7 7 7-7 7 7"/>,
  flow: <path d="M9 3h6v5H9zm-6 13h6v5H3zm12 0h6v5h-6zm-3-8v4m-6 4v-4h12v4"/>,
  github: <path stroke="none" fill="currentColor" d="M12 .9a11.4 11.4 0 0 0-3.6 22.2c.57.1.78-.24.78-.54V20.4c-3.2.7-3.87-1.35-3.87-1.35-.52-1.32-1.27-1.67-1.27-1.67-1.04-.71.08-.7.08-.7 1.14.08 1.75 1.18 1.75 1.18 1.02 1.74 2.67 1.24 3.33.95.1-.74.4-1.24.73-1.53-2.54-.29-5.22-1.27-5.22-5.66 0-1.25.45-2.28 1.18-3.08-.12-.29-.51-1.46.11-3.04 0 0 .96-.31 3.15 1.17a10.94 10.94 0 0 1 5.72 0c2.18-1.48 3.14-1.17 3.14-1.17.63 1.58.23 2.75.12 3.04.73.8 1.17 1.83 1.17 3.08 0 4.4-2.68 5.36-5.23 5.65.41.35.78 1.05.78 2.12v3.17c0 .3.2.64.79.53A11.4 11.4 0 0 0 12 .9Z"/>,
};

export function Icon({ name, size = 18 }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{shapes[name]}</svg>;
}
