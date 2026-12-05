import type { ReadOnlyReason } from "@/lib/api";

/** Short label for the "Read-only" chip's tooltip. */
export function readOnlyTitle(reason: ReadOnlyReason): string {
  return reason === "address"
    ? "Changes are only accepted from the home network or Tailscale"
    : "Set [control] pin in the config to allow changes";
}

/** One line explaining why changes are disabled, and what to do about it. */
export function ReadOnlyNote({
  reason,
  client,
  what,
}: {
  reason: ReadOnlyReason;
  client: string | null;
  what: string;
}) {
  if (reason === "address") {
    return (
      <>
        {what} can only be changed from the home network or over Tailscale. This device reached the Pi from{" "}
        <code>{client ?? "an unknown address"}</code>; connect to Tailscale (or add the address to{" "}
        <code>[control] allow_from</code>) to make changes.
      </>
    );
  }
  return (
    <>
      Changes are disabled. Set <code>pin</code> under <code>[control]</code> in the config to enable them.
    </>
  );
}
