/* The theme switch: a labelled segmented control, Light / Mid / Dark / System. One press goes
   straight to the theme you want (the `t` key still cycles). "System" follows the device. */

import { THEME_LABEL, THEME_OPTIONS, type ThemePref, useTheme } from "../lib/theme";
import { Segmented } from "../ui/basics";

export function ThemeSwitch({ size = "md", theme }: { size?: "sm" | "md"; theme?: ReturnType<typeof useTheme> }) {
  const own = useTheme();
  const { pref, set } = theme ?? own;
  return (
    <span className="theme-switch" data-theme-switch="">
      <Segmented<ThemePref>
        label="Theme"
        size={size}
        value={pref}
        onChange={set}
        options={THEME_OPTIONS.map((value) => ({ value, label: THEME_LABEL[value], title: value === "auto" ? "Follow this device: light by day, dark when the system is dark" : `${THEME_LABEL[value]} theme` }))}
      />
    </span>
  );
}
