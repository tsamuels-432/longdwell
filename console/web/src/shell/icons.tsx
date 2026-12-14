/* The shell's own icons: 24px grid, 1.6px square-capped strokes, no fills except small solid marks
   (class `f`). One per page (the tablet rail and the phone tab bar), plus the bar's controls. */

const PATHS: Record<string, { d: string; f?: string }> = {
  // pages
  overview: { d: "M4.5 4.5h6v8h-6zM13.5 4.5h6v4h-6zM13.5 11.5h6v8h-6zM4.5 15.5h6v4h-6z" },
  run: { d: "M7.5 5v14l11-7z" },
  runs: { d: "M10.5 6.7H20M10.5 12H20M10.5 17.3H20", f: "M4 5h3.4v3.4H4zM4 10.3h3.4v3.4H4zM4 15.6h3.4V19H4z" },
  analysis: { d: "M4.5 19.5h15M7 19.5v-7M12 19.5v-14M17 19.5v-10" },
  pressure: { d: "M4.5 17a7.5 7.5 0 0 1 15 0M12 17l3.8-5.2M3.5 19.5h17" },
  quirks: { d: "M12 4.5v15M5.5 8.2l13 7.6M18.5 8.2l-13 7.6" },
  curiosity: { d: "M9 4h6M10 4.5v5L4.8 19.5h14.4L14 9.5v-5M7.6 14.5h8.8" },
  review: { d: "M3.5 12c2.2-3.6 5-5.5 8.5-5.5s6.3 1.900 8.500 5.500c-2.200 3.600-5 5.500-8.500 5.500S5.700 15.600 3.500 12zM4.500 19.500l15-15", f: "M10 10h4v4h-4z" },
  ask: { d: "M4.5 5.500h15v10.500h-8.500l-4 3.500V16h-2.500z" },
  data: { d: "M4.5 5.500h15v13h-15zM4.500 10h15M4.500 14.300h15M10 5.500v13" },
  workflow: { d: "M4.5 4.500h6v4.500h-6zM13.500 15h6v4.500h-6zM7.500 9v8.200h6" },
  control: { d: "M12 4v7.500M7.800 6.800a7 7 0 1 0 8.400 0" },
  config: { d: "M5 7.500h8M17 7.500h2M5 16.500h2M11 16.500h8", f: "M13 5.500h4v4h-4zM7 14.500h4v4H7z" },
  jobs: { d: "M4.500 6.800l1.500 1.500L8.800 5.500M4.500 12.300l1.500 1.500 2.800-2.800M4.500 17.800l1.500 1.500 2.800-2.800M12 7.200h8M12 12.700h8M12 18.200h8" },
  integrity: { d: "M8.500 5.500H6v14h12v-14h-2.500M9 4h6v3H9zM9 13l2.200 2.200 3.800-4.200" },
  spend: { d: "M4.500 19.500h15M5.500 15.500l4-4.500 3.500 3 5.500-7.500" },
  budget: { d: "M4.500 8.500h15v7h-15zM15.500 6v12", f: "M4.500 8.500h7v7h-7z" },
  settings: { d: "M12 3.500v3M12 17.500v3M3.500 12h3M17.500 12h3M6 6l2.100 2.100M15.900 15.900 18 18M18 6l-2.100 2.100M8.100 15.900 6 18M9 9h6v6H9z" },
  // controls
  more: { d: "", f: "M4.5 10.4h3.2v3.2H4.5zM10.4 10.4h3.2v3.2h-3.2zM16.3 10.4h3.2v3.2h-3.2z" },
  search: { d: "M10.5 16.5a6 6 0 1 0 0-12 6 6 0 0 0 0 12zM15.200 15.200 20 20" },
  close: { d: "M6 6l12 12M18 6 6 18" },
  back: { d: "M14.500 5l-7 7 7 7" },
  expand: { d: "M9.500 6l6 6-6 6" },
  collapse: { d: "M14.500 6l-6 6 6 6" },
};

export type NavIconName = keyof typeof PATHS;

export function NavIcon({ name, size = 22 }: { name: string; size?: number }) {
  const icon = PATHS[name] ?? PATHS.more;
  return (
    <svg className="navicon" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      {icon?.d ? <path d={icon.d} /> : null}
      {icon?.f ? <path className="f" d={icon.f} /> : null}
    </svg>
  );
}
