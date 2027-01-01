"use client";

import { fmtTime } from "@/lib/format";
import { useBmsLinkMutation, useSystem } from "@/lib/queries";

import { usePinned } from "./PinPrompt";
import { Banner, buttonClass, Card, primaryButtonClass, SectionHead } from "./ui";

const DURATIONS = [15, 30, 60, 120];

function label(min: number): string {
  return min < 60 ? `${min} min` : `${min / 60} h`;
}

/** Pause the server's Bluetooth link to the BMS so the JK app can connect (the BMS takes one connection). */
export function BmsLinkControl() {
  const ble = useSystem().data?.ble;
  const pinned = usePinned(useBmsLinkMutation());
  if (!ble) return null;
  const paused = ble.paused && ble.paused_until !== null;

  return (
    <Card>
      <SectionHead title="BMS Bluetooth" />
      {paused ? (
        <div className="mb-3">
          <Banner tone="warn">
            Paused until <b>{fmtTime(ble.paused_until!)}</b>
            {ble.paused_by ? ` (by ${ble.paused_by})` : ""}. You can connect with the JK app now. Readings, history and
            rules that use SOC are on hold until the link comes back. It reconnects by itself at that time.
          </Banner>
        </div>
      ) : (
        <p className="mb-3 text-sm text-muted">
          The BMS accepts one Bluetooth connection at a time, and Ray Vault holds it. To use the JK app, pause the link
          here first. It comes back by itself when the time is up.
        </p>
      )}
      {pinned.error ? (
        <div className="mb-3">
          <Banner tone="bad">{pinned.error}</Banner>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {paused ? (
          <button
            type="button"
            className={primaryButtonClass}
            disabled={pinned.busy}
            onClick={() => pinned.submit((pin) => ({ kind: "resume", pin }))}
          >
            Resume now
          </button>
        ) : null}
        <span className="text-sm text-muted">{paused ? "Change to:" : "Pause for:"}</span>
        {DURATIONS.map((m) => (
          <button
            key={m}
            type="button"
            className={buttonClass}
            disabled={pinned.busy}
            onClick={() => pinned.submit((pin) => ({ kind: "pause", minutes: m, pin }))}
          >
            {label(m)}
          </button>
        ))}
      </div>
      {pinned.dialog}
    </Card>
  );
}
