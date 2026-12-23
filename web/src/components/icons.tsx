// One-weight line icons for the navigation and the few icon buttons.

const P: Record<string, string> = {
  dashboard: "M12 4V2.5M12 21.5V20M4 12H2.5M21.5 12H20M6.3 6.3 5.2 5.2M18.8 18.8l-1.1-1.1M6.3 17.7l-1.1 1.1M18.8 5.2l-1.1 1.1M16.2 12a4.2 4.2 0 1 1-8.4 0 4.2 4.2 0 0 1 8.4 0Z",
  recovery: "M3 12h3.5l2-5 3.5 11 3-8 1.5 2H21",
  sleep: "M20 14.2A8.3 8.3 0 0 1 9.8 4a8.3 8.3 0 1 0 10.2 10.2Z",
  activity: "M5 20v-6M10 20V9M15 20v-8M20 20V4",
  training: "M12 21a7.5 7.5 0 1 0 0-15 7.5 7.5 0 0 0 0 15ZM12 13.5V10M9.5 2.5h5M12 2.5V6M18.2 7.3l1.3-1.3",
  longterm: "M3 18.5c4 0 5-3.5 8-6.5s5.5-6.5 10-6.5M16.5 5.5H21V10",
  prev: "M14.5 5.5 8 12l6.5 6.5",
  next: "M9.5 5.5 16 12l-6.5 6.5",
  sync: "M20 12a8 8 0 1 1-2.3-5.6M20 3.5v5h-5",
};

export const Icon = ({ n }: { n: string }) => <svg viewBox="0 0 24 24" aria-hidden="true"><path d={P[n]} /></svg>;
