// Decorative only. The surrounding control or heading supplies the accessible name.
const paths = {
  meaning: 'M12 2c0 6-4 10-10 10 6 0 10 4 10 10 0-6 4-10 10-10C16 12 12 8 12 2ZM19 2v5m-2.5-2.5h5',
  clusters: 'M12 6a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM22 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM11 18a4 4 0 1 1-8 0 4 4 0 1 1 8 0Z',
  calendar: 'M7 2v5m10-5v5M3 10h18M5 4h14a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 15h1m4 0h3',
  map: 'M2 5l7-3 6 3 7-3v17l-7 3-6-3-7 3ZM9 2v17m6-14v17',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5.5 5.5',
  enter: 'M21 5v9H3m6-6-6 6 6 6',
  fit: 'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M9 12h6m-3-3v6',
  people: 'M14 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM2 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2m0-16a4 4 0 0 1 0 7m1 3a5 5 0 0 1 3 5',
  layers: 'M2 7l10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  check: 'M4 13l5 5L20 6',
  settings: 'M10 2h4l.7 2.5 2 .9 2.4-1.1 2.2 3.5-2 2 .2 2.2 1.8 2-2.2 4-2.6-.6-1.8 1.3L14 22h-4l-.7-3.3-1.8-1.3-2.6.6-2.2-4 1.8-2 .2-2.2-2-2 2.2-3.5 2.4 1.1 2-.9ZM15.5 11.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0Z',
  view: 'M2 6h9m6 0h5M2 18h5m6 0h9M17 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm-4 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  pulse: 'M2 13h5l4-10 4 18 3-8h4',
  sources: 'M2 7a2 2 0 0 1 2-2h6l2 3h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2Z',
  photo: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 17l6-6 5 5 3-3 4 4M16 8h.1',
};

export function Icon({ name, size = 17 }) {
  return (
    <svg aria-hidden="true" focusable="false" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={paths[name]} />
    </svg>
  );
}

export function Mark({ size = 26 }) {
  return (
    <svg className="mark" aria-hidden="true" focusable="false" width={size} height={size} viewBox="0 0 32 32" fill="currentColor">
      <path d="M25 6 12 7 4 19l11 9 12-9L12 7" fill="none" stroke="currentColor" strokeWidth="1.65" />
      <circle cx="25" cy="6" r="2.6" />
      <circle cx="4" cy="19" r="3" />
      <circle cx="15" cy="28" r="2.6" />
      <circle cx="27" cy="19" r="3.6" />
      <path d="M12 0Q13 6 20 7 13 8 12 15 11 8 4 7 11 6 12 0Z" />
    </svg>
  );
}
