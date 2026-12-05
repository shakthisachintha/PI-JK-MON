import type { PiClock } from "@/lib/api";

import { Banner } from "./ui";

/** 330 -> "UTC+05:30" */
export function fmtOffset(min: number): string {
  const a = Math.abs(min);
  return `UTC${min < 0 ? "−" : "+"}${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")}`;
}

export function piClockText(c: PiClock): string {
  return `${c.now} · ${c.timezone} (${fmtOffset(c.utc_offset_min)})`;
}

function browserClock(): { offset: number; timezone: string } {
  return {
    offset: -new Date().getTimezoneOffset(),
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "this device's timezone",
  };
}

/** True when the Pi's clock is in a different timezone from this browser (so schedules run at unexpected times). */
export function clockMismatch(c: PiClock): boolean {
  return c.utc_offset_min !== browserClock().offset;
}

/** Warns when the Pi keeps a different timezone from this device, with the command that fixes it. */
export function PiClockWarning({ clock }: { clock: PiClock }) {
  if (!clockMismatch(clock)) return null;
  const here = browserClock();
  const at = (17 * 60 + here.offset - clock.utc_offset_min + 2880) % 1440;
  const hhmm = `${String(Math.floor(at / 60)).padStart(2, "0")}:${String(at % 60).padStart(2, "0")}`;
  return (
    <Banner tone="warn">
      The Pi&apos;s clock is on <b>{clock.timezone}</b> ({fmtOffset(clock.utc_offset_min)}), but this device is on{" "}
      <b>{here.timezone}</b> ({fmtOffset(here.offset)}). Rules run on the Pi&apos;s time, so 17:00 there is {hhmm} here.
      Fix it on the Pi:{" "}
      <code>sudo timedatectl set-timezone {here.timezone} &amp;&amp; sudo systemctl restart ray-vault</code>
    </Banner>
  );
}
